"""
Kernel model router.

Sits between the gateway/agents and the selectable `ChatBackend`s:

  * one ordered preference list (configured default, then fallbacks);
  * transparent failover, with every failed attempt reported;
  * a synchronous bridge (`chat_silent`) for legacy research pipelines that
    run inside a worker thread;
  * honest `available: false` when every backend is offline.

The router itself is attached to `PluginContext.models`. The `model_backends`
plugin reuses `router.registry`, so the API, chat and tools all see the same
backends. The router never registers a kernel backend, which avoids calling
itself recursively.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Mapping, Optional, Sequence

from .chat_backends import ChatBackendError, ChatBackendRegistry

logger = logging.getLogger("jarvis_one.platform.model_router")


class ModelRouterError(RuntimeError):
    """No backend could answer. `attempts` records every backend tried."""

    def __init__(self, message: str, attempts: Optional[list[dict[str, str]]] = None) -> None:
        super().__init__(message)
        self.attempts = attempts or []


def _dedupe(names: Sequence[str]) -> list[str]:
    seen: list[str] = []
    for name in names:
        if name and name not in seen:
            seen.append(name)
    return seen


class ModelRouter:
    """Ordered, failover-capable local model router with optional task-aware routing."""

    __jarvis_router__ = True
    name = "kernel"

    _CATEGORY_BACKEND_PREFERENCE: dict[str, tuple[str, ...]] = {
        "coding": ("gguf-coder", "gguf-local", "gguf-brain", "gguf-lfm"),
        "deep_reasoning": ("gguf-thinker", "gguf-brain", "gguf-local", "gguf-lfm"),
        "reasoning": ("gguf-brain", "gguf-thinker", "gguf-local", "gguf-lfm"),
        "research": ("gguf-brain", "gguf-local", "gguf-thinker", "gguf-lfm"),
        "tool_calling": ("gguf-local", "gguf-brain", "gguf-lfm", "gguf-coder"),
        "chat": ("gguf-local", "gguf-brain", "gguf-lfm", "gguf-fast"),
        "creative": ("gguf-local", "gguf-brain", "gguf-lfm"),
        "summary": ("gguf-local", "gguf-lfm", "gguf-brain", "gguf-fast"),
        "simple": ("gguf-fast", "gguf-local", "gguf-lfm", "gguf-brain"),
    }

    def __init__(
        self,
        settings: Optional[Mapping[str, Any]] = None,
        *,
        registry: Optional[ChatBackendRegistry] = None,
    ) -> None:
        settings = settings or {}
        self.settings = dict(settings)
        # No kernel backend inside the router: that would call back into itself.
        self.registry = registry or ChatBackendRegistry.from_settings(
            self.settings, models=None, include_kernel=False
        )
        cfg = dict(settings.get("model_backends") or {})
        self.default = str(cfg.get("default") or "gguf-local")
        fallbacks = [str(name) for name in (cfg.get("fallbacks") or []) if name]
        self.preference = _dedupe([self.default, *fallbacks, *self.registry.names])
        self.smart_routing = bool(cfg.get("smart_routing", False))
        self._task_router: Any = None
        if self.smart_routing:
            self._init_task_router()

    def _init_task_router(self) -> Any:
        if self._task_router is None:
            try:
                from jarvis_one.core.smart_model_router import SmartModelRouter

                self._task_router = SmartModelRouter()
            except Exception as exc:  # noqa: BLE001
                logger.debug("SmartModelRouter unavailable: %s", exc)
                self._task_router = False
        return self._task_router if self._task_router is not False else None

    def classify_task(self, prompt: str, *, task_hint: Optional[str] = None) -> tuple[int, str]:
        """Classify prompt complexity (1-10) and task category."""
        router = self._init_task_router()
        if router is not None:
            complexity, category = router.analyze_task(prompt)
        else:
            complexity, category = 2, "simple"
        if task_hint:
            category = str(task_hint).strip().lower() or category
        return int(complexity), str(category)

    # ── introspection ──────────────────────────────────────────────────────

    @property
    def backends(self) -> list[str]:
        return self.registry.names

    async def status(self) -> dict[str, Any]:
        """Return backend availability and the routing order."""
        backends = await self.registry.status()
        available = [item["name"] for item in backends if item.get("available")]
        return {
            "name": self.name,
            "router": True,
            "default": self.default,
            "smart_routing": self.smart_routing,
            "preference": self.preference,
            "backends": backends,
            "available": available,
            "ready": bool(available),
        }

    def _order(
        self,
        backend: Optional[str],
        *,
        prompt: str = "",
        smart: Optional[bool] = None,
        task_hint: Optional[str] = None,
    ) -> tuple[list[str], Optional[dict[str, Any]]]:
        if backend:
            return [backend], None
        use_smart = self.smart_routing if smart is None else bool(smart)
        if not use_smart or (not prompt and not task_hint):
            return list(self.preference), None
        complexity, category = self.classify_task(prompt, task_hint=task_hint)
        preferred = self._CATEGORY_BACKEND_PREFERENCE.get(category, ())
        registered = set(self.registry.names)
        ordered = [name for name in preferred if name in registered]
        order = _dedupe([*ordered, *self.preference])
        return order, {"category": category, "complexity": complexity}

    # ── generation ─────────────────────────────────────────────────────────

    async def generate(
        self,
        prompt: str,
        *,
        system: Optional[str] = None,
        temperature: float = 0.7,
        max_tokens: int = 512,
        backend: Optional[str] = None,
        fallback: Optional[bool] = None,
        json_schema: Optional[dict[str, Any]] = None,
        smart: Optional[bool] = None,
        task_hint: Optional[str] = None,
        messages: Optional[list[dict[str, str]]] = None,
    ) -> dict[str, Any]:
        """Generate with the first backend that answers.

        An explicit `backend` is strict by default; automatic routing fails over.
        When `smart_routing` (or `smart=True`) is enabled, specialist backends
        are ordered by task category and complexity before the fallback chain.
        """
        if not (prompt or "").strip():
            raise ModelRouterError("prompt must not be empty")

        order, task_meta = self._order(
            backend, prompt=prompt, smart=smart, task_hint=task_hint
        )
        if fallback is None:
            fallback = backend is None
        if not fallback:
            order = order[:1]

        attempts: list[dict[str, str]] = []
        for name in order:
            try:
                gen_kwargs: dict[str, Any] = {
                    "system": system,
                    "temperature": float(temperature),
                    "max_tokens": int(max_tokens),
                    "json_schema": json_schema,
                }
                if messages is not None:
                    gen_kwargs["messages"] = messages
                result = await self.registry.generate(
                    name,
                    prompt,
                    **gen_kwargs,
                )
            except ChatBackendError as exc:
                attempts.append({"backend": name, "error": str(exc)})
                logger.debug("Backend %s failed: %s", name, exc)
                continue
            except Exception as exc:  # noqa: BLE001 - keep routing alive
                attempts.append({"backend": name, "error": str(exc) or type(exc).__name__})
                logger.debug("Backend %s crashed: %s", name, exc)
                continue

            routing_info: dict[str, Any] = {
                "requested": backend or "auto",
                "selected": name,
                "attempts": attempts,
            }
            if task_meta is not None:
                routing_info["task"] = task_meta
            result["routing"] = routing_info
            return result

        detail = "; ".join(f"{a['backend']}: {a['error']}" for a in attempts) or "no backends configured"
        raise ModelRouterError(f"no chat backend available ({detail})", attempts)

    async def chat(
        self,
        messages: Sequence[Mapping[str, Any] | Any],
        *,
        system: Optional[str] = None,
        temperature: float = 0.7,
        max_tokens: int = 512,
        backend: Optional[str] = None,
        fallback: Optional[bool] = None,
        json_schema: Optional[dict[str, Any]] = None,
        smart: Optional[bool] = None,
        task_hint: Optional[str] = None,
    ) -> dict[str, Any]:
        """Forward multi-turn messages (and a flattened prompt fallback) to generate."""
        system_parts: list[str] = [system] if system else []
        turns: list[str] = []
        normalized_messages: list[dict[str, str]] = []
        for message in messages or []:
            if isinstance(message, Mapping):
                role = str(message.get("role") or "user").lower()
                content = str(message.get("content") or "")
            else:
                role = str(getattr(message, "role", "user")).lower()
                content = str(getattr(message, "content", ""))
            if role == "system":
                system_parts.append(content)
            elif role == "assistant":
                turns.append(f"ASSISTANT: {content}")
                if content:
                    normalized_messages.append({"role": "assistant", "content": content})
            else:
                turns.append(f"USER: {content}")
                if content:
                    normalized_messages.append({"role": "user", "content": content})

        prompt = "\n".join(turns)
        return await self.generate(
            prompt,
            system="\n\n".join(part for part in system_parts if part) or None,
            temperature=temperature,
            max_tokens=max_tokens,
            backend=backend,
            fallback=fallback,
            json_schema=json_schema,
            smart=smart,
            task_hint=task_hint,
            messages=normalized_messages or None,
        )

    def chat_silent(self, history=None, *, messages=None, **kwargs: Any) -> str:
        """Synchronous bridge for legacy pipelines running in a worker thread.

        When an event loop is running in this thread, callers must move the
        pipeline to a worker (`asyncio.to_thread`) instead of blocking it.
        """
        payload = messages if messages is not None else history or []
        kwargs.pop("use_smart_routing", None)
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            result = asyncio.run(self.chat(payload, **kwargs))
            return str(result.get("content") or "")
        raise ModelRouterError(
            "chat_silent() cannot run inside an active event loop; "
            "execute the pipeline in a worker thread"
        )

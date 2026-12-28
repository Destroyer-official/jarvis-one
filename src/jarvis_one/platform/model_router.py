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
import re
import threading
from typing import Any, Mapping, Optional, Sequence
from urllib.parse import quote, urlsplit, urlunsplit

import httpx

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
        # Tier 2: Coding & Plugin Forge (enable_thinking=false, max_tokens>=2048)
        "coding": ("gguf-coder", "gguf-local", "gguf-brain", "gguf-lfm"),
        "code": ("gguf-coder", "gguf-local", "gguf-brain", "gguf-lfm"),
        "forge": ("gguf-coder", "gguf-local", "gguf-brain", "gguf-lfm"),
        # Tier 4: Heavy reasoning / Critic / Debugging escalation (enable_thinking=true)
        "deep_reasoning": ("gguf-thinker", "gguf-brain", "gguf-local", "gguf-lfm"),
        "reasoning": ("gguf-brain", "gguf-thinker", "gguf-local", "gguf-lfm"),
        "critic": ("gguf-brain", "gguf-thinker", "gguf-local", "gguf-lfm"),
        "debug": ("gguf-brain", "gguf-thinker", "gguf-local", "gguf-lfm"),
        # Tier 3: Tool planning, CodeGraph tracing, memory cards, dynamic GUI
        "tool_calling": ("gguf-local", "gguf-lfm", "gguf-brain", "gguf-coder"),
        "gui": ("gguf-local", "gguf-lfm", "gguf-brain", "gguf-coder"),
        "memory": ("gguf-local", "gguf-lfm", "gguf-brain", "gguf-fast"),
        "code_trace": ("gguf-local", "gguf-coder", "gguf-brain", "gguf-lfm"),
        "research": ("gguf-brain", "gguf-local", "gguf-thinker", "gguf-lfm"),
        # Tier 1: Fast 1.7B synthesis, rewrites, explanations, bilingual, web snippets
        "chat": ("gguf-local", "gguf-lfm", "gguf-brain", "gguf-fast"),
        "creative": ("gguf-lfm", "gguf-local", "gguf-brain"),
        "summary": ("gguf-lfm", "gguf-local", "gguf-fast", "gguf-brain"),
        "rewrite": ("gguf-lfm", "gguf-local", "gguf-fast", "gguf-brain"),
        "explain": ("gguf-lfm", "gguf-local", "gguf-fast", "gguf-brain"),
        "bilingual": ("gguf-local", "gguf-lfm", "gguf-brain"),
        "web_synthesis": ("gguf-lfm", "gguf-local", "gguf-brain"),
        "compress": ("gguf-lfm", "gguf-fast", "gguf-local"),
        "simple": ("gguf-lfm", "gguf-local", "gguf-fast", "gguf-brain"),
    }
    _THINKING_BACKENDS = frozenset({"gguf-brain", "gguf-thinker"})
    _HEAVY_BACKENDS = frozenset(
        {"gguf-brain", "gguf-local", "gguf-coder", "gguf-thinker", "gguf-lfm", "vision_vlm"}
    )
    _LIGHTWEIGHT_MODELS = frozenset({"embedder", "reranker"})
    _PROTECTED_RESIDENT_MODELS = frozenset({"gguf-lfm"})
    _MODEL_ALIASES = {"gguf-local": "gguf-brain", "gguf-thinker": "gguf-coder"}
    _RAM_PRESSURE_PERCENT = 85.0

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
        self._pressure_state_lock = threading.Lock()
        self._pressure_lock = threading.Lock()
        self._pressure_waiters = 0
        self._active_heavy_generations = 0
        self._loaded_model: Optional[str] = None
        self._loaded_model_lock = threading.Lock()
        self._loaded_category: Optional[str] = None
        self._task_router: Any = None
        if self.smart_routing:
            self._init_task_router()

    def _prefer_loaded_model(
        self,
        order: Sequence[str],
        task_meta: Optional[Mapping[str, Any]],
    ) -> list[str]:
        """Prioritize the same warm llama-swap model before considering a swap."""
        with self._loaded_model_lock:
            loaded = self._loaded_model
            loaded_category = self._loaded_category
        if not loaded:
            return list(order)
        if order and order[0] in {"gguf-fast", "gguf-lfm"}:
            return list(order)
        category = task_meta.get("category") if isinstance(task_meta, Mapping) else None
        if category and loaded_category and str(category) != loaded_category:
            return list(order)
        return _dedupe([loaded, *order]) if loaded in set(order) else list(order)

    def _mark_loaded_model(self, name: str, task_meta: Optional[Mapping[str, Any]]) -> None:
        with self._loaded_model_lock:
            self._loaded_model = str(name)
            self._loaded_category = (
                str(task_meta.get("category"))
                if isinstance(task_meta, Mapping) and task_meta.get("category")
                else None
            )

    def current_loaded_model(self) -> Optional[str]:
        with self._loaded_model_lock:
            return self._loaded_model

    @staticmethod
    def _memory_percent() -> float:
        try:
            import psutil
        except ImportError as exc:
            raise ModelRouterError("RAM pressure protection requires psutil") from exc
        return float(psutil.virtual_memory().percent)

    async def _unload_idle_models(self, primary: str) -> None:
        backend = self.registry.get(primary)
        base_url = getattr(backend, "base_url", None) or getattr(backend, "api_base", None)
        if not isinstance(base_url, str) or not base_url:
            raise ModelRouterError(
                f"cannot unload idle models for {primary!r}: backend has no llama-swap base URL"
            )

        parsed = urlsplit(base_url.rstrip("/"))
        path = parsed.path[:-3] if parsed.path.endswith("/v1") else parsed.path
        api_root = urlunsplit((parsed.scheme, parsed.netloc, path.rstrip("/"), "", ""))
        headers = backend._headers() if callable(getattr(backend, "_headers", None)) else {}
        transport = getattr(backend, "_transport", None) or getattr(backend, "api_transport", None)
        async with httpx.AsyncClient(timeout=2.0, headers=headers, transport=transport) as client:
            running_response = await client.get(f"{api_root}/running")
            running_response.raise_for_status()
            payload = running_response.json()
            running = payload.get("running") if isinstance(payload, dict) else None
            if not isinstance(running, list):
                raise ModelRouterError("llama-swap /running returned an invalid response")

            primary_id = self._MODEL_ALIASES.get(primary, primary)
            for item in running:
                if not isinstance(item, dict):
                    continue
                model_id = str(item.get("model") or "").strip()
                canonical_id = self._MODEL_ALIASES.get(model_id, model_id)
                if (
                    not model_id
                    or item.get("state") != "ready"
                    or model_id in self._LIGHTWEIGHT_MODELS
                    or canonical_id in self._PROTECTED_RESIDENT_MODELS
                    or canonical_id == primary_id
                ):
                    continue
                unload_response = await client.post(
                    f"{api_root}/api/models/unload/{quote(model_id, safe='')}"
                )
                unload_response.raise_for_status()
                logger.info("Unloaded idle llama-swap model %s under RAM pressure", model_id)

    async def _generate_with_pressure_guard(
        self,
        name: str,
        prompt: str,
        gen_kwargs: dict[str, Any],
    ) -> dict[str, Any]:
        if name not in self._HEAVY_BACKENDS:
            return await self.registry.generate(name, prompt, **gen_kwargs)

        with self._pressure_state_lock:
            pressure = (
                self._pressure_lock.locked()
                or self._pressure_waiters > 0
                or self._memory_percent() >= self._RAM_PRESSURE_PERCENT
            )
            if pressure:
                self._pressure_waiters += 1
            else:
                self._active_heavy_generations += 1

        if pressure:
            lock_acquired = False
            waiter_registered = True
            generation_active = False
            try:
                while not self._pressure_lock.acquire(blocking=False):
                    await asyncio.sleep(0.01)
                lock_acquired = True
                while True:
                    with self._pressure_state_lock:
                        if self._active_heavy_generations == 0:
                            self._pressure_waiters -= 1
                            waiter_registered = False
                            self._active_heavy_generations += 1
                            generation_active = True
                            break
                    await asyncio.sleep(0.01)
                if self._memory_percent() >= self._RAM_PRESSURE_PERCENT:
                    try:
                        await self._unload_idle_models(name)
                    except ModelRouterError:
                        logger.debug(
                            "RAM pressure guard could not unload idle models for %s; continuing serially",
                            name,
                        )
                return await self.registry.generate(name, prompt, **gen_kwargs)
            finally:
                with self._pressure_state_lock:
                    if generation_active:
                        self._active_heavy_generations -= 1
                    elif waiter_registered:
                        self._pressure_waiters -= 1
                if lock_acquired:
                    self._pressure_lock.release()

        try:
            return await self.registry.generate(name, prompt, **gen_kwargs)
        finally:
            with self._pressure_state_lock:
                self._active_heavy_generations -= 1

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
        if task_hint is None:
            lowered = prompt.lower()
            if any(
                marker in lowered
                for marker in (
                    "http://",
                    "https://",
                    "browser",
                    "screenshot",
                    "viewport",
                    "webpage",
                    "documentation page",
                )
            ):
                category = "tool_calling"
            elif re.search(r"\b(python|javascript|typescript|sql|rust|code|debug|fibonacci|function|script)\b", lowered):
                category = "coding"
            elif re.search(r"\b(prove|theorem|step.by.step|architecture|compare|analyze)\b", lowered):
                category = "deep_reasoning"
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
        order = self._prefer_loaded_model(order, task_meta)
        if fallback is None:
            fallback = backend is None
        if not fallback:
            order = order[:1]

        attempts: list[dict[str, str]] = []
        is_coding_request = (
            str(task_hint or "").strip().lower() in {"code", "coding"}
            or bool(
                re.search(
                    r"\b(python|javascript|typescript|sql|rust|code|debug|function|script|module)\b",
                    prompt.lower(),
                )
            )
        )
        for name in order:
            try:
                effective_max_tokens = int(max_tokens)
                task_category = task_meta.get("category") if task_meta is not None else None
                if name == "gguf-coder" or (
                    (task_category in {"coding", "code", "forge"} or is_coding_request)
                    and name in {"gguf-brain", "gguf-thinker", "gguf-local"}
                ):
                    effective_max_tokens = max(effective_max_tokens, 2048)
                if json_schema is None and name in self._THINKING_BACKENDS:
                    effective_max_tokens = max(effective_max_tokens, 1024)
                gen_kwargs: dict[str, Any] = {
                    "system": system,
                    "temperature": float(temperature),
                    "max_tokens": effective_max_tokens,
                    "json_schema": json_schema,
                }
                if messages is not None:
                    gen_kwargs["messages"] = messages
                result = await self._generate_with_pressure_guard(name, prompt, gen_kwargs)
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
            self._mark_loaded_model(name, task_meta)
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

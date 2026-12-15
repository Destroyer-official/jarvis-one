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
    """Ordered, failover-capable local model router."""

    __jarvis_router__ = True
    name = "kernel"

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
        self.default = str(cfg.get("default") or "ollama")
        fallbacks = [str(name) for name in (cfg.get("fallbacks") or []) if name]
        self.preference = _dedupe([self.default, *fallbacks, *self.registry.names])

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
            "preference": self.preference,
            "backends": backends,
            "available": available,
            "ready": bool(available),
        }

    def _order(self, backend: Optional[str]) -> list[str]:
        if backend:
            return [backend]
        return list(self.preference)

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
    ) -> dict[str, Any]:
        """Generate with the first backend that answers.

        An explicit `backend` is strict by default; automatic routing fails over.
        """
        if not (prompt or "").strip():
            raise ModelRouterError("prompt must not be empty")

        order = self._order(backend)
        if fallback is None:
            fallback = backend is None
        if not fallback:
            order = order[:1]

        attempts: list[dict[str, str]] = []
        for name in order:
            try:
                result = await self.registry.generate(
                    name,
                    prompt,
                    system=system,
                    temperature=float(temperature),
                    max_tokens=int(max_tokens),
                    json_schema=json_schema,
                )
            except ChatBackendError as exc:
                attempts.append({"backend": name, "error": str(exc)})
                logger.debug("Backend %s failed: %s", name, exc)
                continue
            except Exception as exc:  # noqa: BLE001 - keep routing alive
                attempts.append({"backend": name, "error": str(exc) or type(exc).__name__})
                logger.debug("Backend %s crashed: %s", name, exc)
                continue

            result["routing"] = {
                "requested": backend or "auto",
                "selected": name,
                "attempts": attempts,
            }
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
    ) -> dict[str, Any]:
        """Flatten a role/content conversation into a prompt and generate."""
        system_parts: list[str] = [system] if system else []
        turns: list[str] = []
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
            else:
                turns.append(f"USER: {content}")

        prompt = "\n".join(turns)
        return await self.generate(
            prompt,
            system="\n\n".join(part for part in system_parts if part) or None,
            temperature=temperature,
            max_tokens=max_tokens,
            backend=backend,
            fallback=fallback,
            json_schema=json_schema,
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

"""
Model backends plugin — selectable chat providers.

Exposes the `ChatBackendRegistry` (Ollama, kernel router adapter, and offline
legacy Hugging Face models) as agent tools. Listing/status is always safe;
generation is gated by the plugin's `enabled` flag and reports backend failures
verbatim.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Mapping, Optional

import yaml

from jarvis_one.platform.chat_backends import ChatBackendError, ChatBackendRegistry
from jarvis_one.platform.model_router import ModelRouter, ModelRouterError
from jarvis_one.platform.paths import REPO_ROOT
from jarvis_one.platform.plugin import JarvisPlugin, PluginContext, ToolSpec

logger = logging.getLogger("jarvis_one.plugins.model_backends")

DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "default": "ollama",
    "ollama": {"host": "http://localhost:11434", "model": "qwen2.5:3b", "timeout": 120.0},
    "legacy": [],
}


def _resolve(path_value: str) -> Path:
    path = Path(path_value)
    return path if path.is_absolute() else REPO_ROOT / path


def _load_plugins_file(settings: Mapping[str, Any]) -> dict[str, Any]:
    section = settings.get("plugins") or {}
    if not isinstance(section, Mapping) or not section.get("config"):
        return {}
    location = _resolve(str(section["config"]))
    if not location.exists():
        return {}
    try:
        payload = yaml.safe_load(location.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not read %s: %s", location, exc)
        return {}
    entry = (payload.get("plugins") or {}).get("model_backends") if isinstance(payload, Mapping) else None
    return dict(entry) if isinstance(entry, Mapping) else {}


class ModelBackendsPlugin(JarvisPlugin):
    name = "model_backends"
    version = "1.0.0"
    capabilities = ("models", "chat", "providers")

    def __init__(self) -> None:
        self._ctx: Optional[PluginContext] = None
        self.enabled = False
        self.default = "ollama"
        self.registry = ChatBackendRegistry()
        self.router: Optional[ModelRouter] = None

    async def setup(self, context: PluginContext) -> None:
        self._ctx = context
        settings = context.settings or {}

        cfg = dict(DEFAULTS)
        cfg.update(_load_plugins_file(settings))
        cfg.update(dict(settings.get("model_backends") or {}))

        models = getattr(context, "models", None)
        if getattr(models, "__jarvis_router__", False):
            # The gateway attached the kernel router; reuse its registry so the
            # tools, chat and API share one set of backends.
            self.router = models
            self.registry = models.registry
            self.default = models.default
        else:
            self.router = None
            merged = {**settings, "model_backends": cfg}
            self.registry = ChatBackendRegistry.from_settings(merged, models=models)
            self.default = str(cfg.get("default") or "ollama")

        self.enabled = bool(cfg.get("enabled", False))
        logger.info(
            "Model backends ready: enabled=%s default=%s backends=%s router=%s",
            self.enabled,
            self.default,
            ",".join(self.registry.names),
            bool(self.router),
        )

    # ── tools ──────────────────────────────────────────────────────────────

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name="models.backends",
                description=(
                    "List selectable chat backends (Ollama, kernel router, legacy "
                    "offline models) with availability and reasons."
                ),
                handler=self._tool_backends,
                parameters={"type": "object", "properties": {}, "required": []},
                safety="safe",
                category="models",
            ),
            ToolSpec(
                name="models.generate",
                description="Generate text with a selected local chat backend.",
                handler=self._tool_generate,
                parameters={
                    "type": "object",
                    "properties": {
                        "prompt": {"type": "string"},
                        "backend": {
                            "type": "string",
                            "description": "Backend name from models.backends; defaults to config",
                        },
                        "system": {"type": "string"},
                        "temperature": {"type": "number"},
                        "max_tokens": {"type": "integer", "minimum": 1, "maximum": 8192},
                    },
                    "required": ["prompt"],
                },
                safety="caution",
                category="models",
            ),
            ToolSpec(
                name="models.status",
                description="Report plugin enablement, default backend and registry size.",
                handler=self._tool_status,
                parameters={"type": "object", "properties": {}, "required": []},
                safety="safe",
                category="models",
            ),
        ]

    # ── handlers ───────────────────────────────────────────────────────────

    async def _tool_backends(self) -> dict[str, Any]:
        statuses = await self.registry.status()
        payload = {
            "enabled": self.enabled,
            "default": self.default,
            "count": len(statuses),
            "available": [item["name"] for item in statuses if item.get("available")],
            "backends": statuses,
            "routing": {
                "mode": "kernel-router" if self.router is not None else "registry",
                "preference": self.router.preference if self.router else [self.default],
            },
        }
        return payload

    async def _tool_generate(
        self,
        prompt: str,
        backend: Optional[str] = None,
        system: Optional[str] = None,
        temperature: float = 0.7,
        max_tokens: int = 512,
    ) -> dict[str, Any]:
        if not (prompt or "").strip():
            return {"error": "prompt must not be empty", "available": False}
        if not self.enabled:
            return {
                "available": False,
                "decision": "disabled",
                "reason": "plugin disabled; set enabled: true in configs/plugins.yaml",
            }
        requested = (backend or "").strip() or None

        if self.router is not None:
            try:
                result = await self.router.generate(
                    prompt,
                    system=system,
                    temperature=float(temperature),
                    max_tokens=int(max_tokens),
                    backend=requested,
                )
            except ModelRouterError as exc:
                return {
                    "available": False,
                    "backend": requested or self.default,
                    "error": str(exc),
                    "attempts": exc.attempts,
                }
            selected = result.get("backend") or requested or self.default
        else:
            selected = requested or self.default
            try:
                result = await self.registry.generate(
                    selected,
                    prompt,
                    system=system,
                    temperature=float(temperature),
                    max_tokens=int(max_tokens),
                )
            except ChatBackendError as exc:
                return {"available": False, "backend": selected, "error": str(exc)}

        await self._publish(
            "models.generated",
            {"backend": result.get("backend"), "chars": len(result.get("content", ""))},
        )
        return {"available": True, "backend": selected, **result}

    async def _tool_status(self) -> dict[str, Any]:
        statuses = await self.registry.status()
        return {
            "enabled": self.enabled,
            "default": self.default,
            "count": len(statuses),
            "configured": self.registry.names,
            "available": [item["name"] for item in statuses if item.get("available")],
            "router": self.router is not None,
            "preference": self.router.preference if self.router else [self.default],
        }

    async def _publish(self, event_type: str, payload: dict[str, Any]) -> None:
        events = getattr(self._ctx, "events", None) if self._ctx else None
        if events is None:
            return
        try:
            await events.publish(event_type, payload, source=self.name)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Failed to publish %s: %s", event_type, exc)


Plugin = ModelBackendsPlugin

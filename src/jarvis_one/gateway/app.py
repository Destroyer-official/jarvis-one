"""
JARVIS ONE Gateway — FastAPI application.

Exposes the kernel over REST, WebSocket (real-time chat), and SSE (streaming).
Single session per connection; all calls route through the shared MemoryAPI
and FinalSystemIntegration so web, CLI, and voice share one brain.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from jarvis_one.platform.memory_api import MemoryAPI
from jarvis_one.platform.events import EventBus
from jarvis_one.platform.model_router import ModelRouter
from jarvis_one.platform.settings import load_settings
from jarvis_one.platform.paths import ensure_runtime_dirs, LOG_DIR
from jarvis_one.core.final_integration import FinalSystemIntegration
from jarvis_one.platform.registry import PluginRegistry
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.gateway.state import _state, manager

logger = logging.getLogger("jarvis_one.gateway")


# ─────────────────────────────────────────────────────────────────────────────
# Lifespan
# ─────────────────────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = load_settings()
    ensure_runtime_dirs()

    memory = MemoryAPI(settings)
    events = EventBus()
    models = ModelRouter(settings)
    integration = FinalSystemIntegration(settings)
    status = integration.integrate_all_components()

    # Plugin registry: plugins are set up lazily on first use (model downloads
    # can be slow and should not block server startup)
    plugin_registry = PluginRegistry(
        PluginContext(settings=settings, events=events, memory=memory, models=models)
    )
    plugin_registry.discover()  # just discover, don't set up yet

    _state["memory"] = memory
    _state["events"] = events
    _state["models"] = models
    _state["integration"] = integration
    _state["plugin_registry"] = plugin_registry
    _state["settings"] = settings
    _state["integration_status"] = status

    logger.info(
        "Gateway started: integrated=%s modules=%d/%d plugins_discovered=%d",
        status.is_integrated,
        status.integrated_modules,
        status.total_modules,
        len(plugin_registry.plugins),
    )

    yield

    # Shutdown
    try:
        await manager.broadcast("__system__", {"type": "shutdown"})
    except Exception:  # noqa: BLE001
        pass
    try:
        await plugin_registry.teardown_all()
    except Exception:  # noqa: BLE001
        logger.exception("Plugin teardown failed during shutdown")
    logger.info("Gateway stopped.")


app = FastAPI(
    title="JARVIS ONE Gateway",
    version="0.2.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def main() -> int:
    """Run the gateway server (entry point for `jarvis-gateway`)."""
    import uvicorn

    settings = _state.get("settings", {}) or load_settings()
    gateway_cfg = settings.get("gateway", {})
    host = gateway_cfg.get("host", "127.0.0.1")
    port = gateway_cfg.get("port", 8000)
    uvicorn.run(app, host=host, port=port, log_level="info")
    return 0


# ─────────────────────────────────────────────────────────────────────────────
# Routes
# ─────────────────────────────────────────────────────────────────────────────

from jarvis_one.gateway import routes  # noqa: E402
from jarvis_one.gateway.web import WEB_DIR  # noqa: E402

app.include_router(routes.router)
app.mount("/ui", StaticFiles(directory=WEB_DIR, html=True), name="ui")

"""
JARVIS ONE Gateway — FastAPI application.

Exposes the kernel over REST, WebSocket (real-time chat), and SSE (streaming).
Single session per connection; all calls route through the shared MemoryAPI
and FinalSystemIntegration so web, CLI, and voice share one brain.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
import logging
import re

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from jarvis_one import __version__
from jarvis_one.platform.chat_backends import ChatBackendError
from jarvis_one.platform.memory_api import MemoryAPI
from jarvis_one.platform.events import EventBus
from jarvis_one.platform.model_router import ModelRouter, ModelRouterError
from jarvis_one.platform.settings import load_settings
from jarvis_one.platform.paths import ensure_runtime_dirs, LOG_DIR
from jarvis_one.core.final_integration import FinalSystemIntegration
from jarvis_one.platform.registry import PluginRegistry
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.gateway.state import (
    _state,
    bearer_token,
    gateway_token,
    manager,
    token_authorized,
    validate_bind_auth,
)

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

    gateway_cfg = settings.get("gateway") or {}
    validate_bind_auth(str(gateway_cfg.get("host", "127.0.0.1")))

    logger.info(
        "Gateway started: integrated=%s modules=%d/%d plugins_discovered=%d auth=%s",
        status.is_integrated,
        status.integrated_modules,
        status.total_modules,
        len(plugin_registry.plugins),
        "on" if gateway_token() else "off",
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
    version=__version__,
    lifespan=lifespan,
)


# ── Exception contract ───────────────────────────────────────────────────────
# Every error raised by a route handler is mapped to one JSON shape:
#
#     {"detail": <safe human-readable message>, "error_type": <exc class name>}
#
#   ChatBackendError / ModelRouterError  -> 503 (a backend could not answer)
#   KeyError (unknown plugin tool)       -> 503 (the tool is unavailable)
#   ValueError                           -> 400 (the caller sent a bad value)
#   TypeError from signature mismatch    -> 400 (route/plugin kwarg drift:
#       the handler was called with arguments it does not accept)
#   any other Exception                  -> 500, generic detail, full
#       traceback logged server-side only — no message, internals or stack
#       in the response body.
#
# These are Starlette exception handlers, not middleware: they only run when
# a handler raises before a response is sent. Successful responses pass
# through untouched, so StreamingResponse bodies (e.g. SSE chat) are never
# buffered or wrapped; if a stream fails after its first byte Starlette
# keeps the partial body and re-raises instead of replacing it with JSON.
# FastAPI's own HTTPException (401/503 in routes) and RequestValidationError
# (422) handlers keep precedence — they are more specific registrations.


def _error_response(status_code: int, detail: str, error_type: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"detail": detail, "error_type": error_type},
    )


async def _backend_unavailable_handler(request: Request, exc: Exception) -> JSONResponse:
    """ChatBackendError / ModelRouterError: no backend could answer."""
    logger.warning(
        "Backend unavailable on %s %s: %s: %s",
        request.method,
        request.url.path,
        type(exc).__name__,
        exc,
    )
    fallback = (
        "chat backend unavailable"
        if isinstance(exc, ChatBackendError)
        else "model router unavailable"
    )
    return _error_response(503, str(exc) or fallback, type(exc).__name__)


async def _key_error_handler(request: Request, exc: KeyError) -> JSONResponse:
    """KeyError from the plugin registry: the requested tool does not exist."""
    key = exc.args[0] if exc.args else "unknown"
    logger.warning(
        "Unknown plugin tool on %s %s: %r",
        request.method,
        request.url.path,
        key,
    )
    return _error_response(503, f"unknown tool: {key}", type(exc).__name__)


async def _value_error_handler(request: Request, exc: ValueError) -> JSONResponse:
    """ValueError raised by a handler for a bad caller-supplied value."""
    logger.warning(
        "Invalid value on %s %s: %s",
        request.method,
        request.url.path,
        exc,
    )
    return _error_response(400, str(exc) or "invalid request", type(exc).__name__)


# CPython messages for calling a handler with the wrong arguments, e.g.
# "f() got an unexpected keyword argument 'confidence'" when a forwarding
# route and a plugin handler drift apart. Those are caller-visible contract
# mismatches (400); any other TypeError is a bug in our code (500 below).
_SIGNATURE_MISMATCH_RE = re.compile(
    r"unexpected keyword argument"
    r"|multiple values for argument"
    r"|got multiple values"
    r"|missing .*argument"
    r"|takes .* positional arguments? but .* (?:was|were) given",
    re.IGNORECASE,
)


async def _type_error_handler(request: Request, exc: TypeError) -> JSONResponse:
    if _SIGNATURE_MISMATCH_RE.search(str(exc)):
        logger.warning(
            "Handler signature mismatch on %s %s: %s",
            request.method,
            request.url.path,
            exc,
        )
        return _error_response(400, str(exc) or "invalid request", type(exc).__name__)
    logger.error(
        "Unhandled TypeError on %s %s",
        request.method,
        request.url.path,
        exc_info=(type(exc), exc, exc.__traceback__),
    )
    return _error_response(500, "internal server error", type(exc).__name__)


async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Generic fallback: log the traceback, never leak it in the body."""
    logger.error(
        "Unhandled exception on %s %s",
        request.method,
        request.url.path,
        exc_info=(type(exc), exc, exc.__traceback__),
    )
    return _error_response(500, "internal server error", type(exc).__name__)


app.add_exception_handler(ChatBackendError, _backend_unavailable_handler)
app.add_exception_handler(ModelRouterError, _backend_unavailable_handler)
app.add_exception_handler(KeyError, _key_error_handler)
app.add_exception_handler(ValueError, _value_error_handler)
app.add_exception_handler(TypeError, _type_error_handler)
app.add_exception_handler(Exception, _unhandled_exception_handler)

# The gateway is a loopback tool by default. CORS is restricted to loopback
# origins (the bundled console is same-origin). Optional bearer-token auth
# (JARVIS_GATEWAY_TOKEN) gates /api/* when configured, and a non-loopback
# bind without a token refuses to start (see _token_gate / validate_bind_auth).
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"http://(127\.0\.0\.1|localhost)(:\d+)?$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def _token_gate(request, call_next):
    """Optional bearer-token gate for /api/* (off unless a token is configured).

    Configure via JARVIS_GATEWAY_TOKEN env var or gateway.auth_token in
    settings. /api/health stays open for healthchecks. The bundled console
    is same-origin static content; its API calls need the token header when
    auth is enabled.
    """
    path = request.url.path
    if (
        request.method != "OPTIONS"
        and path.startswith("/api/")
        and path != "/api/health"
    ):
        if not token_authorized(bearer_token(request.headers)):
            from fastapi.responses import JSONResponse

            return JSONResponse(
                {"detail": "unauthorized: valid bearer token required"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
    return await call_next(request)


def main() -> int:
    """Run the gateway server (entry point for `jarvis-gateway`)."""
    import uvicorn

    settings = _state.get("settings", {}) or load_settings()
    gateway_cfg = settings.get("gateway", {})
    host = gateway_cfg.get("host", "127.0.0.1")
    port = gateway_cfg.get("port", 8000)
    validate_bind_auth(str(host))
    uvicorn.run(app, host=host, port=port, log_level="info")
    return 0


# ─────────────────────────────────────────────────────────────────────────────
# Routes
# ─────────────────────────────────────────────────────────────────────────────

from jarvis_one.gateway import routes  # noqa: E402
from jarvis_one.gateway.web import WEB_DIR  # noqa: E402

app.include_router(routes.router)
app.mount("/ui", StaticFiles(directory=WEB_DIR, html=True), name="ui")

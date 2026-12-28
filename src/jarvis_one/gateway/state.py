"""
Shared gateway state and accessors.

Holds the module-level state (memory, events, integration, settings) and the
WebSocket connection manager. Both app.py and routes.py import from here to
avoid circular imports.
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from typing import Any, Optional

from fastapi import WebSocket

logger = logging.getLogger("jarvis_one.gateway")

# ─────────────────────────────────────────────────────────────────────────────
# Application state (set in lifespan)
# ─────────────────────────────────────────────────────────────────────────────

_state: dict[str, Any] = {}


def get_memory() -> Any:
    return _state["memory"]


def get_events() -> Any:
    return _state["events"]


def get_integration() -> Any:
    return _state["integration"]


def get_plugin_registry() -> Any:
    return _state.get("plugin_registry")


def get_models() -> Any:
    return _state.get("models")


def get_orchestrator() -> Any:
    return _state.get("orchestrator")


def get_unified_agent() -> Any:
    return _state.get("unified_agent")


# ─────────────────────────────────────────────────────────────────────────────
# Optional bearer-token auth (off unless configured)
# ─────────────────────────────────────────────────────────────────────────────

def gateway_token() -> str:
    """Configured API token: env wins over settings.gateway.auth_token."""
    import os

    for var in ("JARVIS_GATEWAY_TOKEN", "JARVIS__GATEWAY__AUTH_TOKEN"):
        env_token = os.environ.get(var, "").strip()
        if env_token:
            return env_token
    settings = _state.get("settings") or {}
    gateway = settings.get("gateway") or {}
    return str(gateway.get("auth_token") or "").strip()


def token_authorized(provided: Optional[str]) -> bool:
    """Constant-time check; True when no token is configured (loopback default)."""
    import hmac

    expected = gateway_token()
    if not expected:
        return True
    # Bytes comparison: str compare_digest raises on non-ASCII input.
    return hmac.compare_digest(
        str(provided or "").encode("utf-8"), expected.encode("utf-8")
    )


def is_loopback_host(host: str) -> bool:
    import ipaddress

    value = str(host or "").strip().lower()
    if value in ("localhost", "::1"):
        return True
    try:
        return ipaddress.ip_address(value).is_loopback
    except ValueError:
        return False


def validate_bind_auth(host: str) -> None:
    """Fail closed: a non-loopback bind without a token refuses to start."""
    token = gateway_token()
    if token and len(token) < 16:
        logger.warning(
            "gateway auth token is short (<16 chars); use a long random token "
            "(e.g. python -c \"import secrets; print(secrets.token_urlsafe(32))\")"
        )
    if not is_loopback_host(host) and not token:
        raise RuntimeError(
            f"refusing to bind gateway to non-loopback host {host!r} without an "
            "auth token. Set JARVIS_GATEWAY_TOKEN (or gateway.auth_token) to a "
            "long random value, or bind 127.0.0.1 for local-only use."
        )


def bearer_token(headers: Any) -> str:
    """Extract the token from an Authorization: Bearer header, else ''."""
    raw = ""
    try:
        raw = headers.get("authorization") or headers.get("Authorization") or ""
    except Exception:  # noqa: BLE001
        raw = ""
    parts = str(raw).split(None, 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return ""


# ─────────────────────────────────────────────────────────────────────────────
# WebSocket connection manager
# ─────────────────────────────────────────────────────────────────────────────

class ConnectionManager:
    def __init__(self) -> None:
        self.active: dict[str, list[WebSocket]] = defaultdict(list)

    async def connect(self, session_id: str, websocket: WebSocket) -> None:
        if "jarvis.events" in websocket.scope.get("subprotocols", ()):
            await websocket.accept(subprotocol="jarvis.events")
        else:
            await websocket.accept()
        self.active[session_id].append(websocket)
        logger.info("WS connected: session=%s", session_id)

    def disconnect(self, session_id: str, websocket: WebSocket) -> None:
        conns = self.active.get(session_id, [])
        if websocket in conns:
            conns.remove(websocket)
        logger.info("WS disconnected: session=%s", session_id)

    async def broadcast(self, session_id: str, message: dict[str, Any]) -> None:
        text = json.dumps(message, ensure_ascii=False)
        dead = []
        for ws in self.active.get(session_id, []):
            try:
                await ws.send_text(text)
            except Exception:  # noqa: BLE001
                dead.append(ws)
        for ws in dead:
            self.disconnect(session_id, ws)


manager = ConnectionManager()

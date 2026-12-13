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
from typing import Any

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


# ─────────────────────────────────────────────────────────────────────────────
# WebSocket connection manager
# ─────────────────────────────────────────────────────────────────────────────

class ConnectionManager:
    def __init__(self) -> None:
        self.active: dict[str, list[WebSocket]] = defaultdict(list)

    async def connect(self, session_id: str, websocket: WebSocket) -> None:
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

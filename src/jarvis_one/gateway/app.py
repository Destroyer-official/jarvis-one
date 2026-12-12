"""
JARVIS ONE Gateway — FastAPI application.

Exposes the kernel over REST, WebSocket (real-time chat), and SSE (streaming).
Single session per connection; all calls route through the shared MemoryAPI
and FinalSystemIntegration so web, CLI, and voice share one brain.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections import defaultdict
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Query
from fastapi.responses import StreamingResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from jarvis_one.platform.memory_api import MemoryAPI
from jarvis_one.platform.events import EventBus
from jarvis_one.platform.settings import load_settings
from jarvis_one.platform.paths import ensure_runtime_dirs, LOG_DIR
from jarvis_one.core.final_integration import FinalSystemIntegration

logger = logging.getLogger("jarvis_one.gateway")

# ─────────────────────────────────────────────────────────────────────────────
# Application state (set in lifespan)
# ─────────────────────────────────────────────────────────────────────────────

_state: dict[str, Any] = {}


def get_memory() -> MemoryAPI:
    return _state["memory"]


def get_events() -> EventBus:
    return _state["events"]


def get_integration() -> FinalSystemIntegration:
    return _state["integration"]


# ─────────────────────────────────────────────────────────────────────────────
# Request / response models
# ─────────────────────────────────────────────────────────────────────────────

class ChatRequest(BaseModel):
    session_id: str
    message: str
    stream: bool = False


class ChatResponse(BaseModel):
    session_id: str
    response: str
    memories_used: int = 0


class RememberRequest(BaseModel):
    session_id: str
    user_input: str
    assistant_response: str
    facts: list[dict[str, Any]] | None = None
    metadata: dict[str, Any] | None = None


class RecallRequest(BaseModel):
    session_id: str
    query: str
    top_k: int = 5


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


# ─────────────────────────────────────────────────────────────────────────────
# Lifespan
# ─────────────────────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = load_settings()
    ensure_runtime_dirs()

    memory = MemoryAPI(settings)
    events = EventBus()
    integration = FinalSystemIntegration()
    status = integration.integrate_all_components()

    _state["memory"] = memory
    _state["events"] = events
    _state["integration"] = integration
    _state["settings"] = settings
    _state["integration_status"] = status

    logger.info("Gateway started: integrated=%s modules=%d/%d",
                status.is_integrated, status.integrated_modules, status.total_modules)

    yield

    # Shutdown
    try:
        await manager.broadcast("__system__", {"type": "shutdown"})
    except Exception:  # noqa: BLE001
        pass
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
# Routes (defined below)
# ─────────────────────────────────────────────────────────────────────────────

from jarvis_one.gateway import routes  # noqa: E402
app.include_router(routes.router)

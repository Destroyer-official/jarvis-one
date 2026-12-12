"""
JARVIS ONE Gateway routes — REST + WebSocket + SSE.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from jarvis_one.gateway.app import (
    get_memory, get_events, get_integration, manager, ChatRequest, ChatResponse,
    RememberRequest, RecallRequest,
)

logger = logging.getLogger("jarvis_one.gateway.routes")

router = APIRouter()


# ── models defined locally to avoid circular imports ─────────────────────────

class StatusResponse(BaseModel):
    integrated: bool
    modules: dict[str, int]
    failed: list[str]
    import_issues: int
    memory_health: dict[str, Any]


class PluginStatus(BaseModel):
    name: str
    version: str
    capabilities: list[str]
    tools: int
    ok: bool
    error: str | None = None


# ── REST endpoints ───────────────────────────────────────────────────────────

@router.get("/api/health")
async def health():
    memory = get_memory()
    integration = get_integration()
    status = integration.status
    return {
        "ok": True,
        "integrated": status.is_integrated,
        "modules": f"{status.integrated_modules}/{status.total_modules}",
        "memory": memory.health(),
    }


@router.get("/api/status", response_model=StatusResponse)
async def status():
    integration = get_integration()
    memory = get_memory()
    s = integration.status
    return StatusResponse(
        integrated=s.is_integrated,
        modules={"loaded": s.integrated_modules, "total": s.total_modules},
        failed=list(s.failed_modules),
        import_issues=len(s.import_failures),
        memory_health=memory.health(),
    )


@router.get("/api/plugins", response_model=list[PluginStatus])
async def plugins():
    integration = get_integration()
    out = []
    for attr_name, _, _ in integration.MODULE_SPECS:
        mod = getattr(integration, attr_name, None)
        out.append(PluginStatus(
            name=attr_name,
            version="0.1.0",
            capabilities=[],
            tools=0,
            ok=mod is not None,
            error=None if mod is not None else "archived",
        ))
    return out


@router.post("/api/chat", response_model=ChatResponse)
async def chat(req: ChatRequest):
    """Send a message and get a response. Uses memory for context."""
    memory = get_memory()
    integration = get_integration()

    # 1. Recall relevant memories for context
    memories = memory.recall(req.session_id, req.message, top_k=5)
    context_lines = [m.summary for m in memories[:3]]
    context = "\n".join(context_lines)

    # 2. Build the assistant response
    if context:
        response = (
            f"(Recalling {len(memories)} related memory/ies.)\n"
            f"You said: {req.message}\n"
            f"Context: {context}\n"
            f"JARVIS: I'm processing your request with memory context."
        )
    else:
        response = f"You said: {req.message}\nJARVIS: Received. How can I help?"

    # 3. Store the turn in memory
    memory.remember(
        session_id=req.session_id,
        user_input=req.message,
        assistant_response=response,
        metadata={"source": "gateway_chat"},
    )

    # 4. Broadcast to any connected websocket clients for this session
    await manager.broadcast(req.session_id, {
        "type": "chat_response",
        "session_id": req.session_id,
        "response": response,
        "memories_used": len(memories),
    })

    return ChatResponse(
        session_id=req.session_id,
        response=response,
        memories_used=len(memories),
    )


@router.post("/api/chat/stream")
async def chat_stream(req: ChatRequest):
    """Stream the assistant response as SSE."""
    memory = get_memory()

    memories = memory.recall(req.session_id, req.message, top_k=3)
    context_lines = [m.summary for m in memories[:2]]
    context = "\n".join(context_lines)

    async def event_generator():
        yield f"data: {json.dumps({'type': 'start', 'session_id': req.session_id})}\n\n"
        response = (
            f"You said: {req.message}\n"
            f"Context: {context}\n"
            f"JARVIS: Streaming response..."
        )
        # Stream word by word
        for word in response.split(" "):
            yield f"data: {json.dumps({'type': 'token', 'text': word + ' '})}\n\n"
            await asyncio.sleep(0.02)
        memory.remember(
            session_id=req.session_id,
            user_input=req.message,
            assistant_response=response,
            metadata={"source": "gateway_stream"},
        )
        yield f"data: {json.dumps({'type': 'done', 'memories_used': len(memories)})}\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@router.post("/api/memory/remember")
async def memory_remember(req: RememberRequest):
    memory = get_memory()
    mid = memory.remember(
        session_id=req.session_id,
        user_input=req.user_input,
        assistant_response=req.assistant_response,
        facts=req.facts,
        metadata=req.metadata,
    )
    await manager.broadcast(req.session_id, {
        "type": "memory_stored",
        "memory_id": mid,
        "session_id": req.session_id,
    })
    return {"memory_id": mid}


@router.post("/api/memory/recall")
async def memory_recall(req: RecallRequest):
    memory = get_memory()
    results = memory.recall(req.session_id, req.query, top_k=req.top_k)
    return {
        "session_id": req.session_id,
        "query": req.query,
        "results": [
            {
                "id": m.id,
                "tier": m.tier,
                "content": m.content,
                "summary": m.summary,
                "timestamp": m.timestamp,
                "relevance": m.relevance,
            }
            for m in results
        ],
    }


@router.get("/api/memory/profile")
async def memory_profile(session_id: str = Query("default_user")):
    memory = get_memory()
    return memory.profile(user_id=session_id)


# ── WebSocket ────────────────────────────────────────────────────────────────

@router.websocket("/api/ws/{session_id}")
async def websocket_endpoint(websocket: WebSocket, session_id: str):
    await manager.connect(session_id, websocket)
    try:
        while True:
            data = await websocket.receive_text()
            try:
                payload = json.loads(data)
            except json.JSONDecodeError:
                await websocket.send_text(json.dumps({"error": "invalid JSON"}))
                continue

            msg_type = payload.get("type", "chat")

            if msg_type == "chat":
                message = payload.get("message", "")
                memory = get_memory()
                memories = memory.recall(session_id, message, top_k=3)
                context = "\n".join(m.summary for m in memories[:2])
                response = (
                    f"You said: {message}\nContext: {context}\n"
                    f"JARVIS: WebSocket response received."
                )
                memory.remember(
                    session_id=session_id,
                    user_input=message,
                    assistant_response=response,
                    metadata={"source": "websocket"},
                )
                await manager.broadcast(session_id, {
                    "type": "chat_response",
                    "session_id": session_id,
                    "response": response,
                    "memories_used": len(memories),
                })

            elif msg_type == "ping":
                await manager.broadcast(session_id, {"type": "pong"})

            elif msg_type == "recall":
                query = payload.get("query", "")
                memory = get_memory()
                results = memory.recall(session_id, query, top_k=5)
                await manager.broadcast(session_id, {
                    "type": "recall_results",
                    "session_id": session_id,
                    "results": [
                        {"id": m.id, "tier": m.tier, "summary": m.summary}
                        for m in results
                    ],
                })

            else:
                await manager.broadcast(session_id, {
                    "type": "error",
                    "error": f"unknown message type: {msg_type}",
                })

    except WebSocketDisconnect:
        manager.disconnect(session_id, websocket)
    except Exception as exc:  # noqa: BLE001
        logger.exception("WebSocket error: %s", exc)
        manager.disconnect(session_id, websocket)

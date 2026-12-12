"""
JARVIS ONE Gateway routes — REST + WebSocket + SSE.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from typing import Any, Optional

import numpy as np
from fastapi import APIRouter, WebSocket, WebSocketDisconnect, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from jarvis_one.gateway.state import get_memory, get_events, get_integration, manager

logger = logging.getLogger("jarvis_one.gateway.routes")

router = APIRouter()


def _get_plugin_tool(tool_name: str):
    """Look up a plugin tool spec by name (sets up plugin lazily on first use)."""
    reg = get_plugin_registry()
    if reg is None:
        return None
    # Set up plugins that haven't been set up yet
    for name, plugin in reg.plugins.items():
        if name not in reg.failures and not hasattr(plugin, "_setup_done"):
            try:
                import asyncio

                loop = asyncio.get_event_loop()
                loop.run_until_complete(plugin.setup(reg.context))
                plugin._setup_done = True
                # Register tools after setup
                for spec in plugin.tools():
                    if spec.name not in reg._tools:
                        reg._tools[spec.name] = spec
            except Exception as exc:  # noqa: BLE001
                reg.failures[name] = f"setup: {exc}"
                logger.warning("Plugin setup failed: %s: %s", name, exc)
    return reg.tools.get(tool_name)


# ── models defined locally to avoid circular imports ─────────────────────────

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


# ── Voice models ─────────────────────────────────────────────────────────────

class TTSSpeakRequest(BaseModel):
    text: str
    voice: Optional[str] = None


class STTTranscribeRequest(BaseModel):
    audio_b64: str
    language: Optional[str] = None


class WakeWordStartRequest(BaseModel):
    wake_words: Optional[list[str]] = None
    sensitivity: Optional[float] = None


class VADIsSpeechRequest(BaseModel):
    audio_b64: str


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


# ── Voice REST endpoints ─────────────────────────────────────────────────────

@router.post("/api/tts/speak")
async def tts_speak(req: TTSSpeakRequest):
    """Synthesize text to speech using the Kokoro TTS plugin."""
    tool = _get_plugin_tool("tts.speak")
    if tool is None:
        raise HTTPException(status_code=503, detail="TTS plugin not available")
    result = await tool.handler(text=req.text, voice=req.voice)
    return result


@router.post("/api/tts/stop")
async def tts_stop():
    """Stop any ongoing TTS playback."""
    tool = _get_plugin_tool("tts.stop")
    if tool is None:
        raise HTTPException(status_code=503, detail="TTS plugin not available")
    return await tool.handler()


@router.post("/api/stt/transcribe")
async def stt_transcribe(req: STTTranscribeRequest):
    """Transcribe base64-encoded audio to text using Whisper."""
    tool = _get_plugin_tool("stt.transcribe")
    if tool is None:
        raise HTTPException(status_code=503, detail="STT plugin not available")
    return await tool.handler(audio_b64=req.audio_b64, language=req.language)


@router.post("/api/wake_word/start")
async def wake_word_start(req: WakeWordStartRequest):
    """Start wake word detection."""
    tool = _get_plugin_tool("wake_word.start")
    if tool is None:
        raise HTTPException(status_code=503, detail="Wake word plugin not available")
    kwargs = {}
    if req.wake_words is not None:
        kwargs["wake_words"] = req.wake_words
    if req.sensitivity is not None:
        kwargs["sensitivity"] = req.sensitivity
    return await tool.handler(**kwargs)


@router.post("/api/wake_word/stop")
async def wake_word_stop():
    """Stop wake word detection."""
    tool = _get_plugin_tool("wake_word.stop")
    if tool is None:
        raise HTTPException(status_code=503, detail="Wake word plugin not available")
    return await tool.handler()


@router.get("/api/wake_word/status")
async def wake_word_status():
    """Get wake word detection status."""
    tool = _get_plugin_tool("wake_word.status")
    if tool is None:
        raise HTTPException(status_code=503, detail="Wake word plugin not available")
    return await tool.handler()


@router.post("/api/vad/is_speech")
async def vad_is_speech(req: VADIsSpeechRequest):
    """Check if audio contains speech using Silero VAD."""
    tool = _get_plugin_tool("vad.is_speech")
    if tool is None:
        raise HTTPException(status_code=503, detail="VAD plugin not available")
    return await tool.handler(audio_b64=req.audio_b64)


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

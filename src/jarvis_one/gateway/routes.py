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

from jarvis_one.gateway.state import (
    get_memory,
    get_events,
    get_integration,
    get_plugin_registry,
    manager,
)

logger = logging.getLogger("jarvis_one.gateway.routes")

router = APIRouter()


async def _get_plugin_tool(tool_name: str):
    """Return a plugin tool, setting up only its owning plugin on first use."""
    reg = get_plugin_registry()
    if reg is None:
        return None
    return await reg.ensure_tool(tool_name)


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
    setup: bool | None = None
    kind: str = "module"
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


# ── Vision models ────────────────────────────────────────────────────────────

class VisionDetectRequest(BaseModel):
    image_b64: str
    confidence: Optional[float] = None
    iou: Optional[float] = None


class VisionCaptureRequest(BaseModel):
    camera_index: Optional[int] = None
    confidence: Optional[float] = None
    iou: Optional[float] = None


# ── Research models ──────────────────────────────────────────────────────────

class VerifyClaimRequest(BaseModel):
    claim: str
    evidence: list[str]
    threshold: float = 0.5


class DriftCheckRequest(BaseModel):
    reference: list[list[float]]
    test: list[list[float]]
    significance: float = 0.05


class HaltDecisionRequest(BaseModel):
    e_value: float
    prediction_set: list[str]
    shift_detected: bool = False
    stop_step: int = 0
    max_steps: int = 50
    alpha: Optional[float] = None


class AVISRunRequest(BaseModel):
    query: str
    candidates: list[str]
    calibration_scores: Optional[list[float]] = None
    alpha: Optional[float] = None
    shift_detected: bool = False


class PapersIndexRequest(BaseModel):
    force: bool = False


class PapersSearchRequest(BaseModel):
    query: str
    top_k: int = 5


# ── Security models ──────────────────────────────────────────────────────────

class SecurityScopeCheckRequest(BaseModel):
    target: str
    scheme: str = "https"


class SecurityCallRequest(BaseModel):
    tool: str
    arguments: dict[str, Any] = {}
    approved: bool = False
    dry_run: bool = False


class SecurityStatusRequest(BaseModel):
    probe: bool = False


# ── Model backend models ─────────────────────────────────────────────────────

class ModelGenerateRequest(BaseModel):
    prompt: str
    backend: Optional[str] = None
    system: Optional[str] = None
    temperature: float = 0.7
    max_tokens: int = 512


# ── Automation models ────────────────────────────────────────────────────────

class AutomationArmRequest(BaseModel):
    approved: bool = False
    max_steps: Optional[int] = None


class AutomationScreenshotRequest(BaseModel):
    region: Optional[list[int]] = None
    approved: bool = False


class AutomationActRequest(BaseModel):
    action: str
    parameters: dict[str, Any] = {}
    approved: bool = False


class AutomationPlanStep(BaseModel):
    action: str
    parameters: dict[str, Any] = {}


class AutomationPlanRequest(BaseModel):
    steps: list[AutomationPlanStep]
    approved: bool = False
    screenshot_each_step: Optional[bool] = None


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
            kind="module",
            ok=mod is not None,
            error=None if mod is not None else "archived",
        ))
    reg = get_plugin_registry()
    if reg is not None:
        for entry in reg.status():
            out.append(PluginStatus(kind="plugin", **entry))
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
    tool = await _get_plugin_tool("tts.speak")
    if tool is None:
        raise HTTPException(status_code=503, detail="TTS plugin not available")
    result = await tool.handler(text=req.text, voice=req.voice)
    return result


@router.post("/api/tts/stop")
async def tts_stop():
    """Stop any ongoing TTS playback."""
    tool = await _get_plugin_tool("tts.stop")
    if tool is None:
        raise HTTPException(status_code=503, detail="TTS plugin not available")
    return await tool.handler()


@router.post("/api/stt/transcribe")
async def stt_transcribe(req: STTTranscribeRequest):
    """Transcribe base64-encoded audio to text using Whisper."""
    tool = await _get_plugin_tool("stt.transcribe")
    if tool is None:
        raise HTTPException(status_code=503, detail="STT plugin not available")
    return await tool.handler(audio_b64=req.audio_b64, language=req.language)


@router.post("/api/wake_word/start")
async def wake_word_start(req: WakeWordStartRequest):
    """Start wake word detection."""
    tool = await _get_plugin_tool("wake_word.start")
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
    tool = await _get_plugin_tool("wake_word.stop")
    if tool is None:
        raise HTTPException(status_code=503, detail="Wake word plugin not available")
    return await tool.handler()


@router.get("/api/wake_word/status")
async def wake_word_status():
    """Get wake word detection status."""
    tool = await _get_plugin_tool("wake_word.status")
    if tool is None:
        raise HTTPException(status_code=503, detail="Wake word plugin not available")
    return await tool.handler()


@router.post("/api/vad/is_speech")
async def vad_is_speech(req: VADIsSpeechRequest):
    """Check if audio contains speech using Silero VAD."""
    tool = await _get_plugin_tool("vad.is_speech")
    if tool is None:
        raise HTTPException(status_code=503, detail="VAD plugin not available")
    return await tool.handler(audio_b64=req.audio_b64)


# ── Vision REST endpoints ────────────────────────────────────────────────────

@router.post("/api/vision/detect")
async def vision_detect(req: VisionDetectRequest):
    """Detect objects in a base64-encoded image using YOLO."""
    tool = await _get_plugin_tool("vision.detect")
    if tool is None:
        raise HTTPException(status_code=503, detail="Vision plugin not available")
    return await tool.handler(
        image_b64=req.image_b64,
        confidence=req.confidence,
        iou=req.iou,
    )


@router.post("/api/vision/capture")
async def vision_capture(req: VisionCaptureRequest):
    """Capture a camera frame and detect objects in it."""
    tool = await _get_plugin_tool("vision.capture")
    if tool is None:
        raise HTTPException(status_code=503, detail="Vision plugin not available")
    kwargs = {}
    if req.camera_index is not None:
        kwargs["camera_index"] = req.camera_index
    if req.confidence is not None:
        kwargs["confidence"] = req.confidence
    if req.iou is not None:
        kwargs["iou"] = req.iou
    return await tool.handler(**kwargs)


@router.post("/api/vision/describe")
async def vision_describe(req: VisionDetectRequest):
    """Describe what is visible in an image in plain language."""
    tool = await _get_plugin_tool("vision.describe")
    if tool is None:
        raise HTTPException(status_code=503, detail="Vision plugin not available")
    kwargs = {"image_b64": req.image_b64}
    if req.confidence is not None:
        kwargs["confidence"] = req.confidence
    return await tool.handler(**kwargs)


@router.get("/api/vision/status")
async def vision_status():
    """Report vision backend, model and device status."""
    tool = await _get_plugin_tool("vision.status")
    if tool is None:
        raise HTTPException(status_code=503, detail="Vision plugin not available")
    return await tool.handler()


@router.get("/api/vision/classes")
async def vision_classes():
    """List the object classes the detector can recognise."""
    tool = await _get_plugin_tool("vision.classes")
    if tool is None:
        raise HTTPException(status_code=503, detail="Vision plugin not available")
    return await tool.handler()


@router.post("/api/research/papers/index")
async def research_papers_index(req: PapersIndexRequest):
    """(Re)build the local research paper index."""
    tool = await _get_plugin_tool("research.papers_index")
    if tool is None:
        raise HTTPException(status_code=503, detail="Research papers plugin not available")
    return await tool.handler(force=req.force)


@router.post("/api/research/papers/search")
async def research_papers_search(req: PapersSearchRequest):
    """Search the local research paper corpus."""
    tool = await _get_plugin_tool("research.papers_search")
    if tool is None:
        raise HTTPException(status_code=503, detail="Research papers plugin not available")
    return await tool.handler(query=req.query, top_k=req.top_k)


@router.get("/api/research/papers/stats")
async def research_papers_stats():
    """Report corpus and index statistics."""
    tool = await _get_plugin_tool("research.papers_stats")
    if tool is None:
        raise HTTPException(status_code=503, detail="Research papers plugin not available")
    return await tool.handler()


@router.post("/api/research/verify_claim")
async def research_verify_claim(req: VerifyClaimRequest):
    """Check a claim against supplied evidence using the AVIS lexical verifier."""
    tool = await _get_plugin_tool("research.verify_claim")
    if tool is None:
        raise HTTPException(status_code=503, detail="Research AVIS plugin not available")
    return await tool.handler(
        claim=req.claim,
        evidence=req.evidence,
        threshold=req.threshold,
    )


@router.post("/api/research/drift_check")
async def research_drift_check(req: DriftCheckRequest):
    """Detect distribution shift with AVIS linear-time MMD."""
    tool = await _get_plugin_tool("research.drift_check")
    if tool is None:
        raise HTTPException(status_code=503, detail="Research AVIS plugin not available")
    return await tool.handler(
        reference=req.reference,
        test=req.test,
        significance=req.significance,
    )


@router.post("/api/research/halt_decision")
async def research_halt_decision(req: HaltDecisionRequest):
    """Apply the AVIS audit routing policy."""
    tool = await _get_plugin_tool("research.halt_decision")
    if tool is None:
        raise HTTPException(status_code=503, detail="Research AVIS plugin not available")
    return await tool.handler(
        e_value=req.e_value,
        prediction_set=req.prediction_set,
        shift_detected=req.shift_detected,
        stop_step=req.stop_step,
        max_steps=req.max_steps,
        alpha=req.alpha,
    )


@router.post("/api/research/avis_run")
async def research_avis_run(req: AVISRunRequest):
    """Run the full AVIS pipeline over candidate answers."""
    tool = await _get_plugin_tool("research.avis_run")
    if tool is None:
        raise HTTPException(status_code=503, detail="Research AVIS plugin not available")
    return await tool.handler(
        query=req.query,
        candidates=req.candidates,
        calibration_scores=req.calibration_scores,
        alpha=req.alpha,
        shift_detected=req.shift_detected,
    )


# ── Security (Burp MCP) ──────────────────────────────────────────────────────

@router.post("/api/security/status")
async def security_status(req: SecurityStatusRequest = SecurityStatusRequest()):
    """Report Burp MCP configuration and connection state."""
    tool = await _get_plugin_tool("security.status")
    if tool is None:
        raise HTTPException(status_code=503, detail="Security plugin not available")
    return await tool.handler(probe=req.probe)


@router.post("/api/security/scope_check")
async def security_scope_check(req: SecurityScopeCheckRequest):
    """Check whether a target is inside the authorized scope."""
    tool = await _get_plugin_tool("security.scope_check")
    if tool is None:
        raise HTTPException(status_code=503, detail="Security plugin not available")
    return await tool.handler(target=req.target, scheme=req.scheme)


@router.get("/api/security/tools")
async def security_tools():
    """List Burp MCP tools with read/write/active classification."""
    tool = await _get_plugin_tool("security.tools")
    if tool is None:
        raise HTTPException(status_code=503, detail="Security plugin not available")
    return await tool.handler()


@router.post("/api/security/call")
async def security_call(req: SecurityCallRequest):
    """Call a Burp MCP tool through the scope and approval gates."""
    tool = await _get_plugin_tool("security.call")
    if tool is None:
        raise HTTPException(status_code=503, detail="Security plugin not available")
    return await tool.handler(
        tool=req.tool,
        arguments=req.arguments,
        approved=req.approved,
        dry_run=req.dry_run,
    )


@router.get("/api/security/audit")
async def security_audit(limit: int = Query(50, ge=1, le=1000)):
    """Return recent security audit records."""
    tool = await _get_plugin_tool("security.audit_tail")
    if tool is None:
        raise HTTPException(status_code=503, detail="Security plugin not available")
    return await tool.handler(limit=limit)


# ── Model backends ───────────────────────────────────────────────────────────

@router.get("/api/models/backends")
async def models_backends():
    """List selectable local chat backends and their availability."""
    tool = await _get_plugin_tool("models.backends")
    if tool is None:
        raise HTTPException(status_code=503, detail="Model backends plugin not available")
    return await tool.handler()


@router.get("/api/models/status")
async def models_status():
    """Report model backends plugin status."""
    tool = await _get_plugin_tool("models.status")
    if tool is None:
        raise HTTPException(status_code=503, detail="Model backends plugin not available")
    return await tool.handler()


@router.post("/api/models/generate")
async def models_generate(req: ModelGenerateRequest):
    """Generate text with a selected local backend."""
    tool = await _get_plugin_tool("models.generate")
    if tool is None:
        raise HTTPException(status_code=503, detail="Model backends plugin not available")
    return await tool.handler(
        prompt=req.prompt,
        backend=req.backend,
        system=req.system,
        temperature=req.temperature,
        max_tokens=req.max_tokens,
    )


# ── Desktop automation ───────────────────────────────────────────────────────

@router.get("/api/automation/status")
async def automation_status():
    """Report arm state, step budget and controller availability."""
    tool = await _get_plugin_tool("automation.status")
    if tool is None:
        raise HTTPException(status_code=503, detail="Automation plugin not available")
    return await tool.handler()


@router.post("/api/automation/arm")
async def automation_arm(req: AutomationArmRequest):
    """Arm desktop control for a bounded session."""
    tool = await _get_plugin_tool("automation.arm")
    if tool is None:
        raise HTTPException(status_code=503, detail="Automation plugin not available")
    return await tool.handler(approved=req.approved, max_steps=req.max_steps)


@router.post("/api/automation/disarm")
async def automation_disarm():
    """Kill switch for desktop control."""
    tool = await _get_plugin_tool("automation.disarm")
    if tool is None:
        raise HTTPException(status_code=503, detail="Automation plugin not available")
    return await tool.handler()


@router.post("/api/automation/screenshot")
async def automation_screenshot(req: AutomationScreenshotRequest):
    """Capture the screen or a region."""
    tool = await _get_plugin_tool("automation.screenshot")
    if tool is None:
        raise HTTPException(status_code=503, detail="Automation plugin not available")
    return await tool.handler(region=req.region, approved=req.approved)


@router.post("/api/automation/act")
async def automation_act(req: AutomationActRequest):
    """Execute one bounded desktop action."""
    tool = await _get_plugin_tool("automation.act")
    if tool is None:
        raise HTTPException(status_code=503, detail="Automation plugin not available")
    return await tool.handler(
        action=req.action,
        parameters=req.parameters,
        approved=req.approved,
    )


@router.post("/api/automation/run_plan")
async def automation_run_plan(req: AutomationPlanRequest):
    """Execute a bounded list of desktop actions."""
    tool = await _get_plugin_tool("automation.run_plan")
    if tool is None:
        raise HTTPException(status_code=503, detail="Automation plugin not available")
    return await tool.handler(
        steps=[step.model_dump() for step in req.steps],
        approved=req.approved,
        screenshot_each_step=req.screenshot_each_step,
    )


@router.get("/api/automation/windows")
async def automation_windows():
    """List open windows."""
    tool = await _get_plugin_tool("automation.list_windows")
    if tool is None:
        raise HTTPException(status_code=503, detail="Automation plugin not available")
    return await tool.handler()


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

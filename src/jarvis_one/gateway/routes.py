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
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from jarvis_one.gateway.state import (
    bearer_token,
    get_memory,
    get_events,
    get_integration,
    get_models,
    get_plugin_registry,
    manager,
    token_authorized,
)
from jarvis_one.gateway.web import WEB_DIR
from jarvis_one.platform.model_router import ModelRouterError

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
    backend: Optional[str] = None
    temperature: float = Field(0.7, ge=0.0, le=2.0)
    max_tokens: int = Field(512, ge=1, le=8192)


class ChatResponse(BaseModel):
    session_id: str
    response: str
    memories_used: int = 0
    backend: Optional[str] = None
    model: Optional[str] = None
    available: bool = True
    degraded_reason: Optional[str] = None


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


class ResearchDeepRequest(BaseModel):
    topic: str = Field(min_length=3, max_length=500)
    depth: int = Field(2, ge=1, le=3)
    approved: bool = False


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

@router.get("/", include_in_schema=False)
async def console():
    """Serve the kernel web console (static files, no build step)."""
    return FileResponse(WEB_DIR / "index.html")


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


SYSTEM_PROMPT = (
    "You are JARVIS ONE, a local-first AI assistant running on the user's own "
    "machine. Answer concisely and accurately, state uncertainty plainly, and "
    "never claim an action succeeded unless a tool reported success."
)


async def _generate_chat(req: ChatRequest, context: str) -> dict[str, Any]:
    """Generate one chat answer through the kernel router.

    Returns a dict with content/available/backend/model/degraded_reason. A
    missing backend never raises: the caller gets an honest degraded answer.
    """
    router = get_models()
    if router is None:
        return {
            "content": (
                "[No model router is attached]\n"
                "The kernel is running but chat generation is unavailable. "
                "Your message was stored in memory."
            ),
            "available": False,
            "backend": req.backend,
            "model": None,
            "degraded_reason": "model router unavailable",
        }

    system = SYSTEM_PROMPT
    if context:
        system += "\n\nRelevant long-term memory (may be incomplete):\n" + context

    try:
        result = await router.chat(
            [{"role": "user", "content": req.message}],
            system=system,
            temperature=req.temperature,
            max_tokens=req.max_tokens,
            backend=req.backend,
        )
    except ModelRouterError as exc:
        return {
            "content": (
                "[No local model backend is available]\n"
                f"{exc}\n\n"
                "Your message was stored in memory. Start Ollama or configure a "
                "local model, then retry."
            ),
            "available": False,
            "backend": req.backend or getattr(router, "default", None),
            "model": None,
            "degraded_reason": str(exc),
        }

    return {
        "content": str(result.get("content") or ""),
        "available": True,
        "backend": result.get("backend"),
        "model": result.get("model"),
        "degraded_reason": None,
    }


@router.post("/api/chat", response_model=ChatResponse)
async def chat(req: ChatRequest):
    """Send a message and get a model-generated response with memory context."""
    memory = get_memory()

    # 1. Recall relevant memories for context
    memories = memory.recall(req.session_id, req.message, top_k=5)
    context_lines = [m.summary for m in memories[:3]]
    context = "\n".join(context_lines)

    # 2. Generate through the local router (honest degradation if offline)
    result = await _generate_chat(req, context)
    response = result["content"]

    # 3. Store the turn in memory
    memory.remember(
        session_id=req.session_id,
        user_input=req.message,
        assistant_response=response,
        metadata={
            "source": "gateway_chat",
            "backend": result["backend"],
            "available": result["available"],
        },
    )

    # 4. Broadcast to any connected websocket clients for this session
    await manager.broadcast(req.session_id, {
        "type": "chat_response",
        "session_id": req.session_id,
        "response": response,
        "memories_used": len(memories),
        "backend": result["backend"],
        "available": result["available"],
    })

    return ChatResponse(
        session_id=req.session_id,
        response=response,
        memories_used=len(memories),
        backend=result["backend"],
        model=result["model"],
        available=result["available"],
        degraded_reason=result["degraded_reason"],
    )


@router.post("/api/chat/stream")
async def chat_stream(req: ChatRequest):
    """Stream the assistant response as SSE (generated once, then chunked)."""
    memory = get_memory()

    memories = memory.recall(req.session_id, req.message, top_k=3)
    context_lines = [m.summary for m in memories[:2]]
    context = "\n".join(context_lines)

    result = await _generate_chat(req, context)

    async def event_generator():
        yield f"data: {json.dumps({'type': 'start', 'session_id': req.session_id, 'backend': result['backend'], 'available': result['available']})}\n\n"
        # The model answer is produced once; chunks are presentation only.
        for index, word in enumerate(result["content"].split(" ")):
            prefix = "" if index == 0 else " "
            yield f"data: {json.dumps({'type': 'token', 'text': prefix + word})}\n\n"
            await asyncio.sleep(0.02)
        memory.remember(
            session_id=req.session_id,
            user_input=req.message,
            assistant_response=result["content"],
            metadata={
                "source": "gateway_stream",
                "backend": result["backend"],
                "available": result["available"],
            },
        )
        yield f"data: {json.dumps({'type': 'done', 'memories_used': len(memories), 'backend': result['backend'], 'available': result['available'], 'degraded_reason': result['degraded_reason']})}\n\n"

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


@router.get("/api/research/deep/status")
async def research_deep_status():
    """Report deep-research enablement and model readiness."""
    tool = await _get_plugin_tool("research.deep_status")
    if tool is None:
        raise HTTPException(status_code=503, detail="Deep research plugin not available")
    return await tool.handler()


@router.post("/api/research/deep")
async def research_deep_run(req: ResearchDeepRequest):
    """Run an approval-gated deep web research loop."""
    tool = await _get_plugin_tool("research.deep_run")
    if tool is None:
        raise HTTPException(status_code=503, detail="Deep research plugin not available")
    return await tool.handler(topic=req.topic, depth=req.depth, approved=req.approved)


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


# ── System / OS level ────────────────────────────────────────────────────────

class ClipboardReadRequest(BaseModel):
    approved: bool = False


class ClipboardWriteRequest(BaseModel):
    text: str = ""
    approved: bool = False


class NotifyRequest(BaseModel):
    title: str = "JARVIS ONE"
    message: str = ""
    approved: bool = False


class SystemOpenRequest(BaseModel):
    target: str
    approved: bool = False


class SystemLaunchRequest(BaseModel):
    argv: list[str]
    cwd: Optional[str] = None
    approved: bool = False


class SystemTerminateRequest(BaseModel):
    pid: int
    force: bool = False
    approved: bool = False


class SystemShellRequest(BaseModel):
    argv: list[str]
    cwd: Optional[str] = None
    timeout: float = 30
    approved: bool = False


class SystemPowerRequest(BaseModel):
    action: str
    approved: bool = False
    confirm: str = ""
    dry_run: bool = True


class ApprovalRequest(BaseModel):
    approved: bool = False


async def _system_tool(name: str):
    tool = await _get_plugin_tool(name)
    if tool is None:
        raise HTTPException(status_code=503, detail="System plugin not available")
    return tool


@router.get("/api/system/status")
async def system_status():
    """Report system plugin configuration."""
    return await (await _system_tool("system.status")).handler()


@router.get("/api/system/info")
async def system_info():
    """OS/CPU/memory/disk summary."""
    return await (await _system_tool("system.info")).handler()


@router.get("/api/system/processes")
async def system_processes(limit: int = Query(50, ge=1, le=200), name: Optional[str] = None, sort: str = "memory"):
    """List processes (bounded)."""
    return await (await _system_tool("system.processes")).handler(limit=limit, name=name, sort=sort)


@router.get("/api/system/process/{pid}")
async def system_process(pid: int):
    """Detail for one pid."""
    return await (await _system_tool("system.process")).handler(pid=pid)


@router.get("/api/system/disks")
async def system_disks():
    """Disk partitions and usage."""
    return await (await _system_tool("system.disks")).handler()


@router.get("/api/system/network")
async def system_network():
    """Hostname and local interfaces (no external probe)."""
    return await (await _system_tool("system.network")).handler()


@router.get("/api/system/user")
async def system_user():
    """Current user profile (env names only)."""
    return await (await _system_tool("system.user")).handler()


@router.get("/api/system/apps/installed")
async def system_apps_installed(limit: int = Query(200, ge=1, le=1000)):
    """Installed applications inventory."""
    return await (await _system_tool("system.apps_installed")).handler(limit=limit)


@router.get("/api/system/apps/running")
async def system_apps_running(limit: int = Query(100, ge=1, le=500)):
    """Running windows/processes."""
    return await (await _system_tool("system.apps_running")).handler(limit=limit)


@router.get("/api/system/files")
async def system_files(folder: str = "home", query: str = "", limit: int = Query(50, ge=1, le=200)):
    """List a well-known user folder (bounded, home-confined)."""
    return await (await _system_tool("system.files")).handler(folder=folder, query=query, limit=limit)


@router.get("/api/system/autostart")
async def system_autostart_get():
    """Report the per-user login autostart entry."""
    return await (await _system_tool("system.autostart_get")).handler()


@router.post("/api/system/autostart/set")
async def system_autostart_set(req: ApprovalRequest):
    """Install the per-user login autostart entry (enabled + approval)."""
    return await (await _system_tool("system.autostart_set")).handler(approved=req.approved)


@router.post("/api/system/autostart/remove")
async def system_autostart_remove(req: ApprovalRequest):
    """Remove the per-user login autostart entry (enabled + approval)."""
    return await (await _system_tool("system.autostart_remove")).handler(approved=req.approved)


@router.post("/api/system/clipboard/read")
async def system_clipboard_read(req: ClipboardReadRequest):
    """Read clipboard text (sensitive; enabled + approval)."""
    return await (await _system_tool("system.clipboard_read")).handler(approved=req.approved)


@router.post("/api/system/clipboard/write")
async def system_clipboard_write(req: ClipboardWriteRequest):
    """Replace clipboard text (enabled + approval)."""
    return await (await _system_tool("system.clipboard_write")).handler(text=req.text, approved=req.approved)


@router.post("/api/system/notify")
async def system_notify(req: NotifyRequest):
    """Show a desktop notification (enabled + approval)."""
    return await (await _system_tool("system.notify")).handler(title=req.title, message=req.message, approved=req.approved)


@router.post("/api/system/open")
async def system_open(req: SystemOpenRequest):
    """Open an http(s) URL or local path (enabled + approval)."""
    return await (await _system_tool("system.open")).handler(target=req.target, approved=req.approved)


@router.post("/api/system/launch")
async def system_launch(req: SystemLaunchRequest):
    """Launch an executable argv list, no shell (enabled + approval)."""
    return await (await _system_tool("system.launch")).handler(argv=req.argv, cwd=req.cwd, approved=req.approved)


@router.post("/api/system/terminate")
async def system_terminate(req: SystemTerminateRequest):
    """Terminate a process by pid (enabled + approval)."""
    return await (await _system_tool("system.terminate")).handler(pid=req.pid, approved=req.approved, force=req.force)


@router.post("/api/system/shell")
async def system_shell(req: SystemShellRequest):
    """Run an argv command without a shell (enabled + approval)."""
    return await (await _system_tool("system.shell")).handler(
        argv=req.argv, approved=req.approved, timeout=req.timeout, cwd=req.cwd
    )


@router.post("/api/system/power")
async def system_power(req: SystemPowerRequest):
    """Power actions; dry-run by default, execution needs approval + confirm."""
    return await (await _system_tool("system.power")).handler(
        action=req.action, approved=req.approved, confirm=req.confirm, dry_run=req.dry_run
    )


class SystemFileCopyRequest(BaseModel):
    src: str
    dst: str
    overwrite: bool = False
    approved: bool = False


class SystemPathRequest(BaseModel):
    path: str
    approved: bool = False


class SystemArchiveCreateRequest(BaseModel):
    src: str
    dst: str
    approved: bool = False


class SystemAppearanceRequest(BaseModel):
    mode: str
    approved: bool = False


class SystemVolumeRequest(BaseModel):
    action: str
    level: Optional[int] = None
    approved: bool = False


class SystemRegistryReadRequest(BaseModel):
    key_path: str
    approved: bool = False


class SystemEnvSetRequest(BaseModel):
    name: str
    value: str = ""
    approved: bool = False


@router.get("/api/system/files/search")
async def system_files_search(folder: str = "home", query: str = "", limit: int = Query(50, ge=1, le=200)):
    """Recursive bounded search in a user folder."""
    return await (await _system_tool("system.files_search")).handler(folder=folder, query=query, limit=limit)


@router.get("/api/system/startup-items")
async def system_startup_items():
    """Login/startup entries across mechanisms."""
    return await (await _system_tool("system.startup_items")).handler()


@router.get("/api/system/services")
async def system_services(limit: int = Query(200, ge=1, le=1000)):
    """OS services list (bounded)."""
    return await (await _system_tool("system.services")).handler(limit=limit)


@router.get("/api/system/wifi")
async def system_wifi():
    """Current Wi-Fi connection where the OS reports it."""
    return await (await _system_tool("system.wifi")).handler()


@router.get("/api/system/power-scheme")
async def system_power_scheme():
    """Active power plan / battery source."""
    return await (await _system_tool("system.power_scheme")).handler()


@router.get("/api/system/users")
async def system_users(limit: int = Query(200, ge=1, le=1000)):
    """Local user accounts."""
    return await (await _system_tool("system.users")).handler(limit=limit)


@router.get("/api/system/logs")
async def system_logs(name: str = "", lines: int = Query(50, ge=1, le=500)):
    """Tail a JARVIS log file by plain file name."""
    return await (await _system_tool("system.logs")).handler(name=name, lines=lines)


@router.get("/api/system/appearance")
async def system_appearance_get():
    """Dark/light appearance mode."""
    return await (await _system_tool("system.appearance_get")).handler()


@router.get("/api/system/volume")
async def system_volume_get():
    """Speaker volume/mute where the OS reports it."""
    return await (await _system_tool("system.volume_get")).handler()


@router.get("/api/system/archive")
async def system_archive_list(path: str = ""):
    """List entries of a .zip archive inside repo/home."""
    return await (await _system_tool("system.archive_list")).handler(path=path)


@router.post("/api/system/files/copy")
async def system_file_copy(req: SystemFileCopyRequest):
    """Copy a file/folder (enabled + approval)."""
    return await (await _system_tool("system.file_copy")).handler(
        src=req.src, dst=req.dst, overwrite=req.overwrite, approved=req.approved
    )


@router.post("/api/system/files/move")
async def system_file_move(req: SystemFileCopyRequest):
    """Move a file/folder (enabled + approval)."""
    return await (await _system_tool("system.file_move")).handler(
        src=req.src, dst=req.dst, overwrite=req.overwrite, approved=req.approved
    )


@router.post("/api/system/files/mkdir")
async def system_mkdir(req: SystemPathRequest):
    """Create a directory (enabled + approval)."""
    return await (await _system_tool("system.mkdir")).handler(path=req.path, approved=req.approved)


@router.post("/api/system/files/trash")
async def system_file_trash(req: SystemPathRequest):
    """Move a path to the OS trash (enabled + approval)."""
    return await (await _system_tool("system.file_trash")).handler(path=req.path, approved=req.approved)


@router.post("/api/system/archive/create")
async def system_archive_create(req: SystemArchiveCreateRequest):
    """Create a .zip from a file/folder (enabled + approval)."""
    return await (await _system_tool("system.archive_create")).handler(src=req.src, dst=req.dst, approved=req.approved)


@router.post("/api/system/wallpaper")
async def system_wallpaper(req: SystemPathRequest):
    """Set desktop wallpaper (enabled + approval)."""
    return await (await _system_tool("system.wallpaper_set")).handler(path=req.path, approved=req.approved)


@router.post("/api/system/appearance/set")
async def system_appearance_set(req: SystemAppearanceRequest):
    """Set dark/light appearance (enabled + approval)."""
    return await (await _system_tool("system.appearance_set")).handler(mode=req.mode, approved=req.approved)


@router.post("/api/system/volume/set")
async def system_volume_set(req: SystemVolumeRequest):
    """Volume up/down/mute/unmute/set (enabled + approval)."""
    return await (await _system_tool("system.volume_set")).handler(
        action=req.action, level=req.level, approved=req.approved
    )


@router.post("/api/system/registry/read")
async def system_registry_read(req: SystemRegistryReadRequest):
    """Read a Windows registry key (enabled + approval; sensitive names skipped)."""
    return await (await _system_tool("system.registry_read")).handler(key_path=req.key_path, approved=req.approved)


@router.post("/api/system/env/set")
async def system_env_set(req: SystemEnvSetRequest):
    """Set/unset a per-user env var on Windows (enabled + approval)."""
    return await (await _system_tool("system.env_set")).handler(name=req.name, value=req.value, approved=req.approved)


class SystemMediaRequest(BaseModel):
    action: str
    approved: bool = False


@router.get("/api/system/bluetooth")
async def system_bluetooth():
    """Bluetooth devices known to the OS."""
    return await (await _system_tool("system.bluetooth")).handler()


@router.get("/api/system/displays")
async def system_displays():
    """Connected displays / video controllers."""
    return await (await _system_tool("system.displays")).handler()


@router.get("/api/system/printers")
async def system_printers():
    """Installed printers."""
    return await (await _system_tool("system.printers")).handler()


@router.get("/api/system/gpu")
async def system_gpu():
    """GPU/driver inventory."""
    return await (await _system_tool("system.gpu")).handler()


@router.get("/api/system/sessions")
async def system_sessions():
    """Logged-on user sessions."""
    return await (await _system_tool("system.sessions")).handler()


@router.get("/api/system/time")
async def system_time():
    """Local time, timezone and sync status where reported."""
    return await (await _system_tool("system.time")).handler()


@router.get("/api/system/default-apps")
async def system_default_apps():
    """Default browser/mail/pdf handlers."""
    return await (await _system_tool("system.default_apps")).handler()


@router.get("/api/system/connections")
async def system_connections(state: Optional[str] = None, limit: int = Query(100, ge=1, le=500)):
    """Live TCP/UDP connections (bounded, filterable by state)."""
    return await (await _system_tool("system.connections")).handler(state=state, limit=limit)


@router.get("/api/system/fonts")
async def system_fonts(limit: int = Query(50, ge=1, le=500)):
    """Installed font files (count + sample)."""
    return await (await _system_tool("system.fonts")).handler(limit=limit)


@router.post("/api/system/media")
async def system_media(req: SystemMediaRequest):
    """Media transport keys (enabled + approval)."""
    return await (await _system_tool("system.media")).handler(action=req.action, approved=req.approved)


# ── Scheduler ────────────────────────────────────────────────────────────────

class ScheduleCreateRequest(BaseModel):
    name: str
    tool: str
    schedule: dict[str, Any]
    arguments: dict[str, Any] = {}
    approved: bool = False


class ScheduleEnabledRequest(BaseModel):
    enabled: bool = True
    approved: bool = False


async def _scheduler_tool(name: str):
    tool = await _get_plugin_tool(name)
    if tool is None:
        raise HTTPException(status_code=503, detail="Scheduler plugin not available")
    return tool


@router.get("/api/schedules")
async def schedules_list():
    """List scheduled jobs."""
    return await (await _scheduler_tool("schedules.list")).handler()


@router.post("/api/schedules")
async def schedules_create(req: ScheduleCreateRequest):
    """Create a job targeting a safe/caution tool (enabled + approval)."""
    return await (await _scheduler_tool("schedules.create")).handler(
        name=req.name, tool=req.tool, schedule=req.schedule, arguments=req.arguments, approved=req.approved
    )


@router.get("/api/schedules/{job_id}")
async def schedules_get(job_id: str):
    """Get one scheduled job."""
    return await (await _scheduler_tool("schedules.get")).handler(job_id=job_id)


@router.delete("/api/schedules/{job_id}")
async def schedules_delete(job_id: str, approved: bool = Query(False)):
    """Delete a job (enabled + approval)."""
    return await (await _scheduler_tool("schedules.delete")).handler(job_id=job_id, approved=approved)


@router.post("/api/schedules/{job_id}/run")
async def schedules_run(job_id: str, req: ApprovalRequest):
    """Run a job immediately (enabled + approval)."""
    return await (await _scheduler_tool("schedules.run_now")).handler(job_id=job_id, approved=req.approved)


@router.post("/api/schedules/{job_id}/enabled")
async def schedules_set_enabled(job_id: str, req: ScheduleEnabledRequest):
    """Enable/disable a job (enabled + approval)."""
    return await (await _scheduler_tool("schedules.set_enabled")).handler(
        job_id=job_id, enabled=req.enabled, approved=req.approved
    )


# ── System monitor / watcher ─────────────────────────────────────────────────

async def _monitor_tool(name: str):
    tool = await _get_plugin_tool(name)
    if tool is None:
        raise HTTPException(status_code=503, detail="Monitor plugin not available")
    return tool


async def _watcher_tool(name: str):
    tool = await _get_plugin_tool(name)
    if tool is None:
        raise HTTPException(status_code=503, detail="Watcher plugin not available")
    return tool


@router.get("/api/system/monitor/status")
async def monitor_status():
    """Monitor state, thresholds and last sample."""
    return await (await _monitor_tool("monitor.status")).handler()


@router.get("/api/system/monitor/history")
async def monitor_history(limit: int = Query(50, ge=1, le=1000)):
    """Recent metric samples."""
    return await (await _monitor_tool("monitor.history")).handler(limit=limit)


@router.post("/api/system/monitor/sample")
async def monitor_sample_now():
    """Take one metrics sample immediately."""
    return await (await _monitor_tool("monitor.sample_now")).handler()


@router.get("/api/system/watcher/status")
async def watcher_status():
    """Watcher state and configured paths."""
    return await (await _watcher_tool("watcher.status")).handler()


@router.get("/api/system/watcher/events")
async def watcher_events(limit: int = Query(50, ge=1, le=50)):
    """Recent file events from the watcher buffer."""
    return await (await _watcher_tool("watcher.events")).handler(limit=limit)


@router.post("/api/system/watcher/start")
async def watcher_start(req: ApprovalRequest):
    """Start watching configured folders (approval)."""
    return await (await _watcher_tool("watcher.start")).handler(approved=req.approved)


@router.post("/api/system/watcher/stop")
async def watcher_stop(req: ApprovalRequest):
    """Stop watching (approval)."""
    return await (await _watcher_tool("watcher.stop")).handler(approved=req.approved)


# ── Plugin forge (self-creation) ─────────────────────────────────────────────

class ForgeCreateRequest(BaseModel):
    name: str
    description: str = ""
    category: str = "custom"
    safety: str = "safe"
    mode: str = "template"
    code: Optional[str] = None
    dry_run: bool = False
    approved: bool = False


class ForgeNameRequest(BaseModel):
    name: str
    approved: bool = False


class ForgeRemoveRequest(BaseModel):
    name: str
    confirm: str = ""
    approved: bool = False


async def _forge_tool(name: str):
    tool = await _get_plugin_tool(name)
    if tool is None:
        raise HTTPException(status_code=503, detail="Plugin forge not available")
    return tool


@router.get("/api/forge/audit")
async def forge_audit():
    """Self-audit: plugin dirs vs config vs tests."""
    return await (await _forge_tool("forge.audit")).handler()


@router.post("/api/forge/create")
async def forge_create(req: ForgeCreateRequest):
    """Create + validate a new plugin, registered disabled (enabled + approval)."""
    return await (await _forge_tool("forge.create")).handler(
        name=req.name,
        description=req.description,
        category=req.category,
        safety=req.safety,
        mode=req.mode,
        code=req.code,
        dry_run=req.dry_run,
        approved=req.approved,
    )


@router.post("/api/forge/validate")
async def forge_validate(req: ForgeNameRequest):
    """Validate an existing plugin package in a subprocess (approval)."""
    return await (await _forge_tool("forge.validate")).handler(name=req.name, approved=req.approved)


@router.post("/api/forge/enable")
async def forge_enable(req: ForgeNameRequest):
    """Enable a plugin in configs/plugins.yaml (approval)."""
    return await (await _forge_tool("forge.enable")).handler(name=req.name, approved=req.approved)


@router.post("/api/forge/disable")
async def forge_disable(req: ForgeNameRequest):
    """Disable a plugin in configs/plugins.yaml (approval)."""
    return await (await _forge_tool("forge.disable")).handler(name=req.name, approved=req.approved)


@router.post("/api/forge/remove")
async def forge_remove(req: ForgeRemoveRequest):
    """Remove a self-created plugin (approval + confirm=name)."""
    return await (await _forge_tool("forge.remove")).handler(
        name=req.name, confirm=req.confirm, approved=req.approved
    )


@router.post("/api/forge/sync-config")
async def forge_sync_config(req: ApprovalRequest):
    """Add missing disabled config entries for discovered plugins (approval)."""
    return await (await _forge_tool("forge.sync_config")).handler(approved=req.approved)


@router.post("/api/forge/create-tests")
async def forge_create_tests(req: ForgeNameRequest):
    """Generate + run a smoke test for an existing plugin (approval; rolled back on failure)."""
    return await (await _forge_tool("forge.create_tests")).handler(name=req.name, approved=req.approved)


# ── WhatsApp bridge (Baileys POSTs inbound messages here) ───────────────────
#
# The Node bridge POSTs {from, chatId, text, messageId} (plus optional
# forwarded/quoted markers) and expects {reply: string}. Any approved flag in
# the payload is deliberately not modelled here: approval codes consumed
# inside the whatsapp plugin are the only source of approved=True. The
# gateway bearer-token gate already covers /api/* when a token is configured,
# and the plugin additionally refuses fail-closed when no token is set.

class WhatsAppInboundRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    sender: str = Field(default="", alias="from")
    chat_id: str = Field(default="", alias="chatId")
    text: str = ""
    message_id: str = Field(default="", alias="messageId")
    forwarded: bool = False
    quoted: bool = False
    is_forwarded: bool = Field(default=False, alias="isForwarded")


@router.post("/api/whatsapp/inbound")
async def whatsapp_inbound(req: WhatsAppInboundRequest):
    """Handle one inbound WhatsApp message via the whatsapp bridge plugin."""
    tool = await _get_plugin_tool("whatsapp.inbound")
    if tool is None:
        raise HTTPException(status_code=503, detail="WhatsApp bridge plugin not available")
    result = await tool.handler(
        sender=req.sender,
        text=req.text,
        chat_id=req.chat_id,
        message_id=req.message_id,
        forwarded=bool(req.forwarded or req.is_forwarded),
        quoted=req.quoted,
    )
    if isinstance(result, dict):
        reply = result.get("reply")
        if not isinstance(reply, str):
            result = {**result, "reply": "" if reply is None else str(reply)}
        return result
    return {"reply": "" if result is None else str(result)}


# ── WebSocket ────────────────────────────────────────────────────────────────

@router.websocket("/api/ws/{session_id}")
async def websocket_endpoint(websocket: WebSocket, session_id: str):
    # Optional token gate (same policy as HTTP): Authorization header, or
    # ?token= query param (browser WebSocket clients cannot set headers).
    provided = bearer_token(websocket.headers) or websocket.query_params.get("token", "")
    if not token_authorized(provided):
        await websocket.close(code=4401)
        return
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

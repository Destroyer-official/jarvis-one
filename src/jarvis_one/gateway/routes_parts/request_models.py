"""Pydantic request/response models for JARVIS ONE gateway routes."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

class ChatRequest(BaseModel):
    session_id: str
    message: str
    stream: bool = False
    backend: Optional[str] = None
    mode: str = "chat"  # chat | auto | agent
    direct_chat: bool = False
    plan_only: bool = False
    effort: str = "fast"  # fast | deep
    auto_approve_caution: bool = True
    approved_dangerous: bool = True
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
    run_id: Optional[str] = None
    status: Optional[str] = None
    steps: Optional[list[dict[str, Any]]] = None
    pending_step: Optional[dict[str, Any]] = None
    thinking: Optional[str] = None
    trace: Optional[list[dict[str, Any]]] = None
    agents_used: Optional[list[str]] = None
    sent_at: Optional[str] = None
    replied_at: Optional[str] = None
    timings: Optional[dict[str, Any]] = None


class AgentRunRequest(BaseModel):
    prompt: str
    session_id: str = "default"
    backend: Optional[str] = None
    auto_approve_caution: bool = True
    approved_dangerous: bool = True
    max_steps: int = Field(40, ge=1, le=250)
    timeout_s: Optional[float] = Field(None, ge=10.0, le=360.0)
    async_delegate: Optional[bool] = None
    notify_channel: str = ""
    notify_target: str = ""


class AgentResumeRequest(BaseModel):
    run_id: str
    backend: Optional[str] = None


class AgentApproveRequest(BaseModel):
    run_id: str
    approved: bool = True
    backend: Optional[str] = None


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
    cross_session: bool = False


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


class TTSSpeakRequest(BaseModel):
    text: str
    voice: Optional[str] = None


class STTTranscribeRequest(BaseModel):
    audio_b64: str
    language: Optional[str] = None
    command: Optional[str] = None
    format: str = "auto"
    sample_rate: int = 16000


class WakeWordStartRequest(BaseModel):
    wake_words: Optional[list[str]] = None
    sensitivity: Optional[float] = None


class VADIsSpeechRequest(BaseModel):
    audio_b64: str


class VisionDetectRequest(BaseModel):
    image_b64: str
    confidence: Optional[float] = None
    iou: Optional[float] = None


class VisionCaptureRequest(BaseModel):
    camera_index: Optional[int] = None
    confidence: Optional[float] = None
    iou: Optional[float] = None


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


class ModelGenerateRequest(BaseModel):
    prompt: str
    backend: Optional[str] = None
    system: Optional[str] = None
    temperature: float = 0.7
    max_tokens: int = 512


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


class ChatClearRequest(BaseModel):
    session_id: Optional[str] = None
    scope: str = "session"


class FactUpsertRequest(BaseModel):
    category: str = "user"
    key: str
    value: str
    confidence: float = Field(1.0, ge=0.0, le=1.0)


class MemoryGraphNode(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    label: str
    group: str


class MemoryGraphEdge(BaseModel):
    model_config = ConfigDict(extra="allow")

    source: str
    target: str
    label: str


class MemoryGraphResponse(BaseModel):
    ok: bool
    mode: Literal["biomimetic", "code", "galaxy"]
    node_count: int = Field(ge=0)
    edge_count: int = Field(ge=0)
    nodes: list[MemoryGraphNode]
    edges: list[MemoryGraphEdge]
    code_stats: Optional[Any] = None
    cached: bool = False
    latency_ms: float = Field(ge=0.0)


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


class SystemFileCopyRequest(BaseModel):
    src: str
    dst: str
    overwrite: bool = False
    approved: bool = False


class SystemFileWriteRequest(BaseModel):
    path: str
    content: str = ""
    append: bool = False
    overwrite: bool = True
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


class SystemMediaRequest(BaseModel):
    action: str
    approved: bool = False


class ScheduleCreateRequest(BaseModel):
    name: str
    tool: str
    schedule: dict[str, Any]
    arguments: dict[str, Any] = {}
    approved: bool = False


class ScheduleEnabledRequest(BaseModel):
    enabled: bool = True
    approved: bool = False


class ForgeCreateRequest(BaseModel):
    name: str
    description: str = ""
    category: str = "custom"
    safety: str = "safe"
    mode: str = "template"
    code: Optional[str] = None
    functional_test: Optional[dict[str, Any]] = None
    isolated: bool = False
    dry_run: bool = False
    approved: bool = False


class ForgeUpgradeRequest(BaseModel):
    name: str
    description: str = ""
    mode: str = ""
    code: Optional[str] = None
    update_test: bool = False
    approved: bool = False


class ForgeNameRequest(BaseModel):
    name: str
    approved: bool = False


class ForgeRemoveRequest(BaseModel):
    name: str
    confirm: str = ""
    approved: bool = False


class WhatsAppInboundRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    sender: str = Field(default="", alias="from")
    chat_id: str = Field(default="", alias="chatId")
    text: str = ""
    message_id: str = Field(default="", alias="messageId")
    forwarded: bool = False
    quoted: bool = False
    is_forwarded: bool = Field(default=False, alias="isForwarded")


class RouteQueryRequest(BaseModel):
    query: str
    top_k: int = 5
    kind: Optional[str] = None


class WarmExecRequest(BaseModel):
    code: Optional[str] = None
    command: Optional[str] = None
    cwd: Optional[str] = None
    timeout: float = 30.0
    approved_delete: bool = False


class CodeGraphIndexRequest(BaseModel):
    root: Optional[str] = None
    max_files: int = 800


class WhatsAppSendRequest(BaseModel):
    to: str
    text: str = ""
    path: str = ""


class DelegateSubworkerRequest(BaseModel):
    role: str
    goal: str
    session_id: str = "web-delegate"
    max_steps: Optional[int] = None
    backend: Optional[str] = None


class BiomimeticRetainRequest(BaseModel):
    content: str
    network: str = "world"
    entity: str = ""
    slot: str = ""
    confidence: float = 0.85
    importance: float = 0.7
    session_id: str = "__global__"
    bypass_gate: bool = False


class KnowledgeIngestRequest(BaseModel):
    url: Optional[str] = None
    feed_url: Optional[str] = None
    github_repo: Optional[str] = None
    local_path: Optional[str] = None
    limit: int = Field(5, ge=1, le=20)


class DesktopSteerRequest(BaseModel):
    instruction: str = Field(..., min_length=1, max_length=1000)


class DesktopControlRequest(BaseModel):
    action: str = Field(..., min_length=1, max_length=64)
    action_speed: Optional[str] = None
    model_speed: Optional[str] = None
    keep_focus: Optional[bool] = None
    style: Optional[str] = None
    mode: Optional[str] = None
    only_app: Optional[str] = None


class GoalEnqueueRequest(BaseModel):
    goal: str = Field(..., min_length=1, max_length=4000)
    session_id: str = Field(default="hud:owner", max_length=120)
    priority: int = Field(default=5, ge=1, le=10)


class WikiLessonRequest(BaseModel):
    pattern: str = Field(..., min_length=1, max_length=300)
    root_cause: str = Field(..., min_length=1, max_length=1000)
    fix: str = Field(..., min_length=1, max_length=1000)
    source_run_id: str = Field(default="", max_length=64)

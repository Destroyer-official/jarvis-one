"""Typed contracts for the dynamic autonomous execution engine (D02).

Every structure here is a strict, versioned Pydantic model:
  * unknown fields are rejected (``extra="forbid"``),
  * arrays are bounded,
  * enums are explicit,
  * serialization is wrapped in a ``{"schema_version", "kind", "data"}`` envelope.

Model-authored proposals (:class:`GoalProposal`) are deliberately separate from
server-attested contracts (:class:`GoalSpec`, :class:`Observation`,
:class:`Outcome`).  The planner model can propose intent; only trusted code
attests identities, evidence and outcomes.
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal, Mapping, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

CONTRACT_VERSION = 1
MAX_EVIDENCE_VALUE_BYTES = 8192


class ContractError(ValueError):
    """Raised when a contract payload is malformed or violates schema rules."""


class ContractVersionError(ContractError):
    """Raised when a contract envelope carries an unsupported schema version."""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class GoalMode(str, Enum):
    CONVERSATION = "conversation"
    EXPLAIN = "explain"
    OBSERVE = "observe"
    ACT = "act"
    SCHEDULE = "schedule"
    CONTROL = "control"


class OutcomeState(str, Enum):
    VERIFIED = "verified"
    ALREADY_SATISFIED = "already_satisfied"
    PARTIAL = "partial"
    WAITING = "waiting"
    BLOCKED = "blocked"
    UNKNOWN = "unknown"
    FAILED = "failed"
    CANCELLED = "cancelled"


class EffectClass(str, Enum):
    OBSERVE = "observe"
    REVERSIBLE_WRITE = "reversible_write"
    IRREVERSIBLE_WRITE = "irreversible_write"
    EXTERNAL = "external"
    CONTROL = "control"
    SCHEDULE = "schedule"


class RetryClass(str, Enum):
    NONE = "none"
    TRANSIENT = "transient"
    IDEMPOTENT = "idempotent"
    PROVIDER_POLL = "provider_poll"


class Authority(str, Enum):
    PROVIDER = "provider"
    OS_API = "os_api"
    REGISTRY = "registry"
    TOOL = "tool"
    MEMORY = "memory"
    MODEL = "model"


class Completeness(str, Enum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    UNKNOWN = "unknown"


class DeliveryState(str, Enum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    DELIVERED = "delivered"
    FAILED = "failed"
    UNCERTAIN = "uncertain"


class IntentDecision(str, Enum):
    INFORMATION = "information"
    INSTRUCTION = "instruction"
    CHANGE = "change"
    CONTINUATION = "continuation"
    CANCELLATION = "cancellation"
    HYPOTHETICAL = "hypothetical"
    SOCIAL = "social"


class EvidenceType:
    """Canonical observation/effect type names used for capability composition."""

    INSTALLED_APP_INVENTORY = "installed_application_inventory"
    SOFTWARE_INSTALLED = "software_installed"
    SOFTWARE_ABSENT = "software_absent"
    SOFTWARE_REMOVAL_RECEIPT = "software_removal_receipt"
    SOFTWARE_REMOVAL_VERIFIED = "software_removal_verified"
    SOFTWARE_INSTALL_RECEIPT = "software_install_receipt"
    RUNNING_WINDOW_LIST = "running_window_list"
    WINDOW_CLOSE_RECEIPT = "window_close_receipt"
    WINDOW_ABSENT = "window_absent"
    RUNNING_PROCESS_LIST = "running_process_list"
    PROCESS_TERMINATION_RECEIPT = "process_termination_receipt"
    PROCESS_EXIT = "process_exit"
    APP_OPEN_RECEIPT = "application_open_receipt"
    SYSTEM_INFO_SNAPSHOT = "system_info_snapshot"
    DISK_USAGE = "disk_usage"
    TIME_READING = "time_reading"
    FILE_LISTING = "file_listing"
    FILE_CONTENT = "file_content"
    FILE_WRITTEN = "file_written"
    DIRECTORY_EXISTS = "directory_exists"
    DOWNLOAD_MEASUREMENT = "download_measurement"
    MESSAGE_SUBMISSION_RECEIPT = "message_submission_receipt"
    MESSAGE_DELIVERED = "message_delivered"
    SCHEDULE_PERSISTED = "schedule_persisted"
    RESEARCH_SOURCES = "research_sources"
    PAGE_NAVIGATION = "page_navigation"
    SCREENSHOT_CAPTURE = "screenshot_capture"
    GENERIC_TOOL_RESULT = "generic_tool_result"


_EVIDENCE_NAME_PATTERN = r"^[a-z][a-z0-9_]{1,63}$"


def _bounded_json(value: Any) -> Any:
    """Best-effort JSON-safe conversion of an arbitrary tool result."""
    if value is None or isinstance(value, (bool, int, float, str)):
        if isinstance(value, str) and len(value) > 2000:
            return value[:2000] + "...(truncated)"
        return value
    if isinstance(value, Mapping):
        return {str(k): _bounded_json(v) for k, v in list(value.items())[:64]}
    if isinstance(value, (list, tuple)):
        return [_bounded_json(v) for v in list(value)[:64]]
    try:
        # Pydantic models, dataclasses, Path, etc.
        dumped = json.loads(json.dumps(value, default=str))
        return _bounded_json(dumped)
    except Exception:  # noqa: BLE001
        return str(value)[:500]


class StrictModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
        str_strip_whitespace=True,
    )


class VersionedModel(StrictModel):
    """Adds envelope (de)serialization with explicit schema versioning."""

    def contract_kind(self) -> str:
        return type(self).__name__

    def to_envelope(self) -> dict[str, Any]:
        return {
            "schema_version": CONTRACT_VERSION,
            "kind": self.contract_kind(),
            "data": self.model_dump(mode="json"),
        }

    @classmethod
    def from_envelope(cls, payload: Mapping[str, Any]) -> Any:
        if not isinstance(payload, Mapping):
            raise ContractError(f"{cls.__name__} envelope must be an object")
        kind = str(payload.get("kind") or "")
        if kind != cls.__name__:
            raise ContractError(f"expected envelope kind {cls.__name__!r}, got {kind!r}")
        schema_version = payload.get("schema_version")
        if not isinstance(schema_version, int):
            raise ContractVersionError(f"{cls.__name__} envelope missing integer schema_version")
        data = payload.get("data")
        if not isinstance(data, Mapping):
            raise ContractError(f"{cls.__name__} envelope data must be an object")
        if schema_version > CONTRACT_VERSION:
            raise ContractVersionError(
                f"{cls.__name__} schema_version {schema_version} is newer than supported {CONTRACT_VERSION}"
            )
        migrated = migrate_contract_data(cls.__name__, schema_version, dict(data))
        return cls.model_validate(migrated)


# Registry of per-kind migrations: kind -> {from_version: callable(data)->data}
_MIGRATIONS: dict[str, dict[int, Any]] = {}


def register_migration(kind: str, from_version: int) -> Any:
    def _wrap(fn: Any) -> Any:
        _MIGRATIONS.setdefault(kind, {})[from_version] = fn
        return fn

    return _wrap


def migrate_contract_data(kind: str, from_version: int, data: dict[str, Any]) -> dict[str, Any]:
    version = int(from_version)
    while version < CONTRACT_VERSION:
        fn = _MIGRATIONS.get(kind, {}).get(version)
        if fn is None:
            # Version 1 introduced the envelope; version 0 means "bare model dict".
            if version == 0:
                version = 1
                continue
            raise ContractVersionError(f"no migration for {kind} from schema_version {version}")
        data = fn(data)
        version += 1
    return data


# ── Run context ─────────────────────────────────────────────────────────────


class ProgressBudget(StrictModel):
    max_steps: int = Field(default=8, ge=1, le=250)
    max_repairs: int = Field(default=2, ge=0, le=20)
    max_alternatives: int = Field(default=1, ge=0, le=10)
    max_ui_batch: int = Field(default=5, ge=1, le=20)
    max_replans: int = Field(default=12, ge=0, le=100)


class RunContext(VersionedModel):
    """Per-request execution context. Never shared across overlapping requests."""

    run_id: str = Field(min_length=1, max_length=64)
    request_id: str = Field(default_factory=lambda: uuid.uuid4().hex[:16])
    parent_run_id: Optional[str] = Field(default=None, max_length=64)
    principal_id: str = Field(default="owner", max_length=128)
    channel: str = Field(default="console", max_length=64)
    session_id: str = Field(default="default", max_length=256)
    source_message_id: Optional[str] = Field(default=None, max_length=256)
    locale: str = Field(default="en", max_length=32)
    timezone: str = Field(default="UTC", max_length=64)
    allowed_scopes: list[str] = Field(default_factory=list, max_length=32)
    created_at: float = Field(default_factory=time.time)
    deadline_seconds: float = Field(default=240.0, gt=0, le=3600)
    budgets: ProgressBudget = Field(default_factory=ProgressBudget)
    catalog_revision: str = Field(default="", max_length=64)
    dynamic_mode: Literal["off", "shadow", "enforce"] = "enforce"
    forbidden_tools: list[str] = Field(default_factory=list, max_length=256)
    forbidden_prefixes: list[str] = Field(default_factory=list, max_length=64)
    forbid_dangerous: bool = False
    read_only: bool = False
    auto_approve_caution: bool = False
    approved_dangerous: bool = False
    delete_only_approval: bool = False
    snapshot_refs: dict[str, str] = Field(default_factory=dict)
    metrics: dict[str, float] = Field(default_factory=dict)

    @property
    def deadline_at(self) -> float:
        return float(self.created_at) + float(self.deadline_seconds)

    def is_expired(self, now: Optional[float] = None) -> bool:
        return (time.time() if now is None else now) >= self.deadline_at

    def remaining_seconds(self, now: Optional[float] = None) -> float:
        return max(0.0, self.deadline_at - (time.time() if now is None else now))

    @classmethod
    def for_request(
        cls,
        run_id: Optional[str] = None,
        *,
        session_id: str = "default",
        channel: str = "console",
        principal_id: str = "owner",
        source_message_id: Optional[str] = None,
        budgets: Optional[ProgressBudget] = None,
        deadline_seconds: float = 240.0,
        dynamic_mode: Literal["off", "shadow", "enforce"] = "enforce",
        **extra: Any,
    ) -> "RunContext":
        return cls(
            run_id=run_id or uuid.uuid4().hex[:12],
            session_id=session_id,
            channel=channel,
            principal_id=principal_id,
            source_message_id=source_message_id,
            budgets=budgets or ProgressBudget(),
            deadline_seconds=deadline_seconds,
            dynamic_mode=dynamic_mode,
            **extra,
        )


# ── Goals & entities ────────────────────────────────────────────────────────


class EntityRef(VersionedModel):
    canonical_id: str = Field(default="", max_length=256)
    kind: str = Field(min_length=1, max_length=64)
    display_name: str = Field(default="", max_length=200)
    owner: Optional[str] = Field(default=None, max_length=128)
    source: Literal["user", "inventory", "system", "memory", "tool", "model"] = "user"
    observed_version: str = Field(default="", max_length=128)
    match_candidates: list[str] = Field(default_factory=list, max_length=16)
    observed_at: float = Field(default_factory=time.time)
    freshness_seconds: float = Field(default=3600.0, gt=0, le=86400 * 30)
    ambiguity: bool = False
    identity_checks: list[str] = Field(default_factory=list, max_length=16)

    def is_fresh(self, now: Optional[float] = None) -> bool:
        ts = time.time() if now is None else now
        return (ts - float(self.observed_at)) <= float(self.freshness_seconds)


class GoalProposal(StrictModel):
    """Compact typed decision produced by a planning model (untrusted)."""

    goal_id: str = Field(default="g1", max_length=32)
    mode: GoalMode = GoalMode.ACT
    subject_kind: str = Field(default="generic", max_length=64)
    subject_mention: str = Field(default="", max_length=200)
    desired_relation: str = Field(default="", max_length=64)
    desired_value: Any = None
    constraints: dict[str, Any] = Field(default_factory=dict)
    hypothetical: bool = False
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)


class GoalSpec(VersionedModel):
    """Server-attested goal with a trusted subject and required evidence."""

    goal_id: str = Field(min_length=1, max_length=32)
    source_text: str = Field(default="", max_length=2000)
    source_span: Optional[tuple[int, int]] = None
    mode: GoalMode = GoalMode.ACT
    subject_class: str = Field(default="generic", max_length=64)
    subject: Optional[EntityRef] = None
    desired_relation: str = Field(default="", max_length=64)
    desired_value: Any = None
    constraints: dict[str, Any] = Field(default_factory=dict)
    prohibited_effects: list[str] = Field(default_factory=list, max_length=16)
    required_evidence: list[str] = Field(default_factory=list, max_length=16)
    freshness_seconds: float = Field(default=300.0, gt=0, le=86400 * 30)
    dependencies: list[str] = Field(default_factory=list, max_length=16)
    deliverables: list[str] = Field(default_factory=list, max_length=16)
    needs_live_fact: bool = False
    origin: Literal["model", "server", "legacy"] = "model"

    @field_validator("required_evidence")
    @classmethod
    def _valid_evidence_names(cls, values: list[str]) -> list[str]:
        import re

        for value in values:
            if not re.match(_EVIDENCE_NAME_PATTERN, value):
                raise ValueError(f"invalid evidence type name: {value!r}")
        return values


# ── Capabilities ────────────────────────────────────────────────────────────


class CapabilitySpec(VersionedModel):
    version: str = Field(default="1.0.0", max_length=32)
    description: str = Field(default="", max_length=500)
    input_schema: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any] = Field(default_factory=dict)
    produces: list[str] = Field(default_factory=list, max_length=16)
    observes: list[str] = Field(default_factory=list, max_length=16)
    requires: list[str] = Field(default_factory=list, max_length=16)
    changes: list[str] = Field(default_factory=list, max_length=16)
    effect_class: EffectClass = EffectClass.OBSERVE
    supported_platforms: list[str] = Field(default_factory=lambda: ["*"], max_length=8)
    availability_probe: Optional[str] = Field(default=None, max_length=128)
    cost_estimate: float = Field(default=1.0, ge=0.0, le=3600.0)
    timeout_seconds: float = Field(default=60.0, gt=0, le=3600.0)
    retry_class: RetryClass = RetryClass.NONE
    permission_scope: list[str] = Field(default_factory=list, max_length=16)
    verification_adapter: Optional[str] = Field(default=None, max_length=64)
    compensation: Optional[str] = Field(default=None, max_length=64)
    subject_kinds: list[str] = Field(default_factory=list, max_length=16)
    entity_argument: Optional[str] = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def _bounded_names(self) -> "CapabilitySpec":
        import re

        for name in [*self.produces, *self.observes, *self.requires, *self.changes]:
            if not re.match(_EVIDENCE_NAME_PATTERN, name):
                raise ValueError(f"invalid evidence type name: {name!r}")
        return self


# ── Plans ───────────────────────────────────────────────────────────────────


class PlanStep(VersionedModel):
    step_id: str = Field(min_length=1, max_length=32)
    goal_ids: list[str] = Field(default_factory=list, max_length=16)
    capability_id: str = Field(min_length=1, max_length=128)
    capability_version: str = Field(default="1.0.0", max_length=32)
    argument_bindings: dict[str, Any] = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list, max_length=16)
    preconditions: list[str] = Field(default_factory=list, max_length=16)
    expected_evidence: list[str] = Field(default_factory=list, max_length=16)
    timeout_seconds: float = Field(default=60.0, gt=0, le=3600.0)
    on_unsupported: Literal["clarify", "block", "research", "skip"] = "block"


class PlanResult(VersionedModel):
    plan_id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    run_id: str = Field(default="", max_length=64)
    intent: Literal["action", "chat"] = "chat"
    goal_summary: str = Field(default="", max_length=1000)
    goals: list[GoalSpec] = Field(default_factory=list, max_length=16)
    steps: list[PlanStep] = Field(default_factory=list, max_length=64)
    source: Literal["model", "server", "legacy"] = "legacy"
    created_at: float = Field(default_factory=time.time)
    catalog_revision: str = Field(default="", max_length=64)
    direct_reply: str = Field(default="", max_length=4000)
    degraded_reason: Optional[str] = Field(default=None, max_length=500)
    notes: list[str] = Field(default_factory=list, max_length=32)
    undeclared_effects: list[str] = Field(default_factory=list, max_length=32)


# ── Observations & outcomes ─────────────────────────────────────────────────


class Observation(VersionedModel):
    id: str = Field(default_factory=lambda: "obs-" + uuid.uuid4().hex[:12])
    run_id: str = Field(default="", max_length=64)
    evidence_type: str = Field(min_length=1, max_length=64)
    producing_adapter: str = Field(min_length=1, max_length=128)
    target_id: str = Field(default="", max_length=256)
    collected_at: float = Field(default_factory=time.time)
    value: Any = None
    units: str = Field(default="", max_length=32)
    provenance: dict[str, Any] = Field(default_factory=dict)
    authority: Authority = Authority.TOOL
    scope: str = Field(default="", max_length=128)
    completeness: Completeness = Completeness.UNKNOWN
    errors: list[str] = Field(default_factory=list, max_length=8)
    artifact_ref: Optional[str] = Field(default=None, max_length=256)
    freshness_seconds: float = Field(default=300.0, gt=0, le=86400 * 30)
    step_id: Optional[int] = None

    @field_validator("value")
    @classmethod
    def _bound_value(cls, value: Any) -> Any:
        bounded = _bounded_json(value)
        try:
            size = len(json.dumps(bounded, default=str).encode("utf-8"))
        except Exception:  # noqa: BLE001
            return str(bounded)[:1000]
        if size > MAX_EVIDENCE_VALUE_BYTES:
            return {"truncated": True, "preview": str(bounded)[:2000]}
        return bounded

    def is_fresh(self, *, now: Optional[float] = None, max_age: Optional[float] = None) -> bool:
        ts = time.time() if now is None else now
        age = ts - float(self.collected_at)
        limit = float(self.freshness_seconds if max_age is None else max_age)
        return 0.0 <= age <= limit

    @property
    def ok(self) -> bool:
        return not self.errors


class Outcome(VersionedModel):
    goal_id: str = Field(min_length=1, max_length=32)
    state: OutcomeState = OutcomeState.UNKNOWN
    reason_code: str = Field(default="", max_length=128)
    satisfied_predicates: list[str] = Field(default_factory=list, max_length=16)
    missing_predicates: list[str] = Field(default_factory=list, max_length=16)
    evidence_ids: list[str] = Field(default_factory=list, max_length=32)
    side_effects: list[str] = Field(default_factory=list, max_length=16)
    open_questions: list[str] = Field(default_factory=list, max_length=8)
    next_permissible_action: str = Field(default="", max_length=128)
    detail: str = Field(default="", max_length=1000)
    observed_at: Optional[float] = None

    @property
    def is_success(self) -> bool:
        return self.state in {OutcomeState.VERIFIED, OutcomeState.ALREADY_SATISFIED}


class Delivery(VersionedModel):
    destination_ref: str = Field(default="", max_length=256)
    recipient_identity: str = Field(default="", max_length=256)
    outbox_key: str = Field(default="", max_length=128)
    provider_ack: Optional[str] = Field(default=None, max_length=256)
    attempted_at: Optional[float] = None
    observed_state: DeliveryState = DeliveryState.PENDING
    content_hash: str = Field(default="", max_length=64)

    @staticmethod
    def content_digest(text: str) -> str:
        return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()[:32]


class CapabilityGap(VersionedModel):
    evidence_type: str = Field(min_length=1, max_length=64)
    kind: Literal[
        "missing_capability",
        "capability_unavailable",
        "permission_denied",
        "unverified_capability",
        "missing_information",
        "backend_unavailable",
    ] = "missing_capability"
    detail: str = Field(default="", max_length=500)
    candidates: list[str] = Field(default_factory=list, max_length=16)


class IntentProposal(StrictModel):
    """Strict schema the intent model must satisfy (never trusted for permissions)."""

    decision: IntentDecision = IntentDecision.INFORMATION
    goals: list[GoalProposal] = Field(default_factory=list, max_length=8)
    direct_reply: str = Field(default="", max_length=2000)
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    clarification_needed: bool = False
    clarification_question: str = Field(default="", max_length=300)


INTENT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["decision", "goals", "confidence"],
    "properties": {
        "decision": {
            "type": "string",
            "enum": [item.value for item in IntentDecision],
        },
        "direct_reply": {"type": "string"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "clarification_needed": {"type": "boolean"},
        "clarification_question": {"type": "string"},
        "goals": {
            "type": "array",
            "maxItems": 8,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["goal_id", "mode", "subject_kind", "subject_mention", "desired_relation", "desired_value"],
                "properties": {
                    "goal_id": {"type": "string"},
                    "mode": {"type": "string", "enum": [m.value for m in GoalMode]},
                    "subject_kind": {"type": "string"},
                    "subject_mention": {"type": "string"},
                    "desired_relation": {"type": "string"},
                    "desired_value": {},
                    "constraints": {"type": "object"},
                    "hypothetical": {"type": "boolean"},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                },
            },
        },
    },
}


# ── Legacy checkpoint migration ─────────────────────────────────────────────

_RUN_STATUS_TO_STATE = {
    "completed": OutcomeState.VERIFIED.value,
    "failed": OutcomeState.FAILED.value,
    "cancelled": OutcomeState.CANCELLED.value,
    "awaiting_approval": OutcomeState.WAITING.value,
    "planned": OutcomeState.UNKNOWN.value,
    "running": OutcomeState.UNKNOWN.value,
}


def migrate_legacy_run_dict(data: Mapping[str, Any]) -> dict[str, Any]:
    """Upgrade a pre-D02 ``WorklistRun.to_dict()`` payload in place (returns new dict).

    Old checkpoints have no ``run_context``/``goals``/``observations``/``outcomes``/
    ``public_events`` keys.  This adds empty defaults plus a derived RunContext so
    old runs resume without sharing any state with new ones.
    """
    out = dict(data)
    out.setdefault("contract_version", CONTRACT_VERSION)
    if not isinstance(out.get("run_context"), dict) or not out["run_context"].get("run_id"):
        created = out.get("created_at")
        out["run_context"] = RunContext(
            run_id=str(out.get("run_id") or uuid.uuid4().hex[:12]),
            session_id=str(out.get("session_id") or "default"),
            channel="legacy-checkpoint",
            created_at=float(created) if isinstance(created, (int, float)) else time.time(),
            dynamic_mode="shadow",
        ).model_dump(mode="json")
    out.setdefault("goals", [])
    out.setdefault("observations", [])
    out.setdefault("outcomes", [])
    out.setdefault("public_events", [])
    out.setdefault("deliveries", [])
    out.setdefault("intent_shadow", {})
    return out


def serialize_contract(model: VersionedModel) -> dict[str, Any]:
    return model.to_envelope()

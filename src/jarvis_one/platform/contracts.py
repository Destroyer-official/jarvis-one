"""
Typed contracts shared by planner, runner, verifier, channels and HUD.

These records are the authoritative vocabulary for "what the owner wanted to be
true" (``GoalSpec``), "what was independently observed" (``Evidence``) and
"what the system is allowed to claim" (``GoalResult`` / ``RunAggregate``).

Design rules enforced here:

* A goal is completed only when a verifier accepts independent evidence.
  Model prose can explain a result but never change a ``GoalStatus``.
* Identity is a first-class field. ``Target`` and ``Request`` both carry a
  principal so nothing crosses channels by accident.
* Uncertain external effects stay ``UNKNOWN``. A timeout is never recorded as
  a failure, because the effect may still have happened.
* Everything serialises to plain JSON so it can be checkpointed, replayed and
  diffed against the legacy ``WorklistRun`` payloads.

This module deliberately imports nothing from the orchestrator. Mapping helpers
accept duck-typed objects to avoid an import cycle with ``orchestrator.py``.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any

__all__ = [
    "Approval",
    "Capability",
    "Delivery",
    "DeliveryState",
    "EffectClass",
    "Evidence",
    "GoalResult",
    "GoalSpec",
    "GoalStatus",
    "Request",
    "RunAggregate",
    "RunState",
    "Target",
    "canonical_digest",
    "capability_from_tool_spec",
    "new_id",
    "now_iso",
    "run_state_from_worklist",
    "snapshot_from_worklist",
    "step_state_map",
]


# --------------------------------------------------------------------------- #
# primitives
# --------------------------------------------------------------------------- #


def now_iso() -> str:
    """Current UTC instant as an ISO-8601 string with an explicit offset."""
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    """Short, sortable-ish opaque identifier such as ``g-1f3c9a2b``."""
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def canonical_digest(payload: Any) -> str:
    """Stable sha256 over a JSON payload.

    Used to bind an approval to the exact target and arguments that were
    previewed, so a replan that changes either one invalidates the approval.
    """
    try:
        blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    except (TypeError, ValueError):  # pragma: no cover - defensive
        blob = repr(payload)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _parse_iso(value: str) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _seconds_between(earlier: str, later: str) -> float | None:
    start, end = _parse_iso(earlier), _parse_iso(later)
    if start is None or end is None:
        return None
    return (end - start).total_seconds()


# --------------------------------------------------------------------------- #
# states
# --------------------------------------------------------------------------- #


class RunState(str, Enum):
    """Lifecycle of a durable run. Delivery is tracked separately."""

    RECEIVED = "received"
    PLANNING = "planning"
    EXECUTING = "executing"
    VERIFYING = "verifying"
    COMPLETED = "completed"
    WAITING_FOR_INPUT = "waiting_for_input"
    WAITING_FOR_APPROVAL = "waiting_for_approval"
    BLOCKED = "blocked"
    REPAIRING = "repairing"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


class GoalStatus(str, Enum):
    """Per-goal verdict produced only by a verifier."""

    VERIFIED = "verified"
    FAILED = "failed"
    BLOCKED = "blocked"
    PENDING = "pending"
    UNKNOWN = "unknown"


class DeliveryState(str, Enum):
    """Transport state of an outbound message, independent of goal success."""

    QUEUED = "queued"
    ACCEPTED = "accepted"
    DELIVERED = "delivered"
    READ = "read"
    FAILED = "failed"
    UNKNOWN = "unknown"


class EffectClass(str, Enum):
    """What a capability can do to the world."""

    READ = "read"
    REVERSIBLE_WRITE = "reversible_write"
    IRREVERSIBLE_WRITE = "irreversible_write"
    EXTERNAL_DELIVERY = "external_delivery"
    PROCESS_CONTROL = "process_control"
    CODE_EXECUTION = "code_execution"


TERMINAL_RUN_STATES = frozenset(
    {
        RunState.COMPLETED,
        RunState.PARTIAL,
        RunState.FAILED,
        RunState.CANCELLED,
        RunState.EXPIRED,
    }
)

_ALLOWED_TRANSITIONS: dict[RunState, frozenset[RunState]] = {
    RunState.RECEIVED: frozenset(
        {RunState.PLANNING, RunState.CANCELLED, RunState.EXPIRED, RunState.FAILED}
    ),
    RunState.PLANNING: frozenset(
        {
            RunState.EXECUTING,
            RunState.WAITING_FOR_INPUT,
            RunState.WAITING_FOR_APPROVAL,
            RunState.BLOCKED,
            RunState.CANCELLED,
            RunState.FAILED,
            RunState.EXPIRED,
        }
    ),
    RunState.EXECUTING: frozenset(
        {
            RunState.VERIFYING,
            RunState.REPAIRING,
            RunState.WAITING_FOR_APPROVAL,
            RunState.WAITING_FOR_INPUT,
            RunState.BLOCKED,
            RunState.PARTIAL,
            RunState.FAILED,
            RunState.CANCELLED,
            RunState.EXPIRED,
        }
    ),
    RunState.REPAIRING: frozenset(
        {
            RunState.EXECUTING,
            RunState.VERIFYING,
            RunState.BLOCKED,
            RunState.PARTIAL,
            RunState.FAILED,
            RunState.CANCELLED,
            RunState.EXPIRED,
        }
    ),
    RunState.VERIFYING: frozenset(
        {
            RunState.COMPLETED,
            RunState.PARTIAL,
            RunState.REPAIRING,
            RunState.BLOCKED,
            RunState.FAILED,
            RunState.CANCELLED,
            RunState.EXPIRED,
        }
    ),
    RunState.WAITING_FOR_INPUT: frozenset(
        {
            RunState.PLANNING,
            RunState.EXECUTING,
            RunState.CANCELLED,
            RunState.EXPIRED,
            RunState.FAILED,
        }
    ),
    RunState.WAITING_FOR_APPROVAL: frozenset(
        {
            RunState.EXECUTING,
            RunState.CANCELLED,
            RunState.EXPIRED,
            RunState.FAILED,
        }
    ),
    RunState.BLOCKED: frozenset(
        {RunState.PLANNING, RunState.REPAIRING, RunState.CANCELLED, RunState.EXPIRED}
    ),
}


def can_transition(current: RunState | str, target: RunState | str) -> bool:
    """Whether ``current -> target`` is a legal run transition."""
    try:
        src, dst = RunState(current), RunState(target)
    except ValueError:
        return False
    if src in TERMINAL_RUN_STATES:
        return False
    return dst in _ALLOWED_TRANSITIONS.get(src, frozenset())


def is_terminal(state: RunState | str) -> bool:
    try:
        return RunState(state) in TERMINAL_RUN_STATES
    except ValueError:
        return False


# --------------------------------------------------------------------------- #
# identity
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Target:
    """A resolved thing an effect will touch.

    ``stable_id`` must survive a replan: an executable identity plus window
    handle for apps, origin plus page identity for web, canonical path plus
    file identity for files. ``resolved_at`` records when it was last checked
    so callers can enforce freshness before mutating.
    """

    kind: str
    stable_id: str
    resolved_source: str = ""
    resolved_at: str = field(default_factory=now_iso)
    details: dict[str, Any] = field(default_factory=dict)

    def digest(self) -> str:
        """Identity digest used for approval binding."""
        return canonical_digest(
            {"kind": self.kind, "stable_id": self.stable_id, "details": self.details}
        )

    def same_identity(self, other: Target | None) -> bool:
        """True when both targets denote the same real object."""
        if other is None:
            return False
        return self.kind == other.kind and self.stable_id == other.stable_id

    def age_seconds(self, reference: str | None = None) -> float | None:
        return _seconds_between(self.resolved_at, reference or now_iso())

    def is_fresh(self, max_age_seconds: float, reference: str | None = None) -> bool:
        age = self.age_seconds(reference)
        return age is not None and 0 <= age <= max_age_seconds

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "stable_id": self.stable_id,
            "resolved_source": self.resolved_source,
            "resolved_at": self.resolved_at,
            "details": dict(self.details),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Target:
        return cls(
            kind=str(data.get("kind") or "unknown"),
            stable_id=str(data.get("stable_id") or ""),
            resolved_source=str(data.get("resolved_source") or ""),
            resolved_at=str(data.get("resolved_at") or now_iso()),
            details=dict(data.get("details") or {}),
        )


@dataclass(frozen=True)
class Request:
    """An authenticated inbound turn before planning."""

    channel: str
    principal: str
    external_message_id: str = ""
    conversation_id: str = ""
    trust_class: str = "owner_local"
    received_at: str = field(default_factory=now_iso)
    locale: str = "en-US"
    timezone_name: str = "UTC"
    deadline_seconds: float = 60.0
    request_id: str = field(default_factory=lambda: new_id("req"))
    forwarded: bool = False
    quoted_message_id: str = ""
    cancellation_token: str = ""

    def dedupe_key(self) -> str:
        """Channel-scoped identity for exactly-once inbound handling."""
        message = self.external_message_id or self.request_id
        return f"{self.channel}:{self.principal}:{self.conversation_id}:{message}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "channel": self.channel,
            "principal": self.principal,
            "external_message_id": self.external_message_id,
            "conversation_id": self.conversation_id,
            "trust_class": self.trust_class,
            "received_at": self.received_at,
            "locale": self.locale,
            "timezone": self.timezone_name,
            "deadline_seconds": self.deadline_seconds,
            "forwarded": self.forwarded,
            "quoted_message_id": self.quoted_message_id,
            "cancellation_token": self.cancellation_token,
            "dedupe_key": self.dedupe_key(),
        }


# --------------------------------------------------------------------------- #
# goals and evidence
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class GoalSpec:
    """One independently verifiable desired outcome.

    ``required_evidence`` names the evidence kinds a verifier must see. An
    empty tuple means "no verifier contract declared", which always fails
    closed rather than defaulting to success.
    """

    goal_id: str
    intent: str
    action: str
    source_span: str = ""
    target: Target | None = None
    scope: dict[str, Any] = field(default_factory=dict)
    constraints: dict[str, Any] = field(default_factory=dict)
    required_evidence: tuple[str, ...] = ()
    freshness_seconds: float = 300.0
    completion_criteria: str = ""
    unresolved_references: tuple[str, ...] = ()
    allowed_effects: tuple[str, ...] = ()
    fallback: str = "report_unavailable"
    timeout_seconds: float = 45.0
    required: bool = True
    depends_on: tuple[str, ...] = ()

    def quantity(self) -> str:
        return str(self.constraints.get("quantity") or "")

    def to_dict(self) -> dict[str, Any]:
        return {
            "goal_id": self.goal_id,
            "intent": self.intent,
            "action": self.action,
            "source_span": self.source_span,
            "target": self.target.to_dict() if self.target else None,
            "scope": dict(self.scope),
            "constraints": dict(self.constraints),
            "required_evidence": list(self.required_evidence),
            "freshness_seconds": self.freshness_seconds,
            "completion_criteria": self.completion_criteria,
            "unresolved_references": list(self.unresolved_references),
            "allowed_effects": list(self.allowed_effects),
            "fallback": self.fallback,
            "timeout_seconds": self.timeout_seconds,
            "required": self.required,
            "depends_on": list(self.depends_on),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> GoalSpec:
        target = data.get("target")
        return cls(
            goal_id=str(data.get("goal_id") or new_id("g")),
            intent=str(data.get("intent") or "answer"),
            action=str(data.get("action") or ""),
            source_span=str(data.get("source_span") or ""),
            target=Target.from_dict(target) if isinstance(target, Mapping) else None,
            scope=dict(data.get("scope") or {}),
            constraints=dict(data.get("constraints") or {}),
            required_evidence=tuple(data.get("required_evidence") or ()),
            freshness_seconds=float(data.get("freshness_seconds") or 300.0),
            completion_criteria=str(data.get("completion_criteria") or ""),
            unresolved_references=tuple(data.get("unresolved_references") or ()),
            allowed_effects=tuple(data.get("allowed_effects") or ()),
            fallback=str(data.get("fallback") or "report_unavailable"),
            timeout_seconds=float(data.get("timeout_seconds") or 45.0),
            required=bool(data.get("required", True)),
            depends_on=tuple(data.get("depends_on") or ()),
        )


@dataclass(frozen=True)
class Evidence:
    """An independently observed fact, tied to a capability and a target.

    ``rejected_reason`` is set when the observer itself knows the sample is
    unusable (loading screen, partial file, empty result). Rejected evidence is
    retained for diagnosis but never satisfies a goal.
    """

    capability: str
    kind: str
    value: Any = None
    observed_at: str = field(default_factory=now_iso)
    observer: str = "unknown"
    target: Target | None = None
    units: str = ""
    artifact_ref: str = ""
    provenance: str = ""
    sensitivity: str = "public"
    rejected_reason: str = ""
    evidence_id: str = field(default_factory=lambda: new_id("ev"))

    @property
    def usable(self) -> bool:
        return not self.rejected_reason

    def age_seconds(self, reference: str | None = None) -> float | None:
        return _seconds_between(self.observed_at, reference or now_iso())

    def is_fresh(self, max_age_seconds: float, reference: str | None = None) -> bool:
        age = self.age_seconds(reference)
        return age is not None and 0 <= age <= max_age_seconds

    def numeric(self) -> float | None:
        """Best-effort finite positive number, or ``None``."""
        value = self.value
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            number = float(value)
        elif isinstance(value, str):
            try:
                number = float(value.strip())
            except ValueError:
                return None
        else:
            return None
        if number != number or number in (float("inf"), float("-inf")):
            return None
        return number

    def to_dict(self) -> dict[str, Any]:
        return {
            "evidence_id": self.evidence_id,
            "capability": self.capability,
            "kind": self.kind,
            "value": self.value,
            "observed_at": self.observed_at,
            "observer": self.observer,
            "target": self.target.to_dict() if self.target else None,
            "units": self.units,
            "artifact_ref": self.artifact_ref,
            "provenance": self.provenance,
            "sensitivity": self.sensitivity,
            "rejected_reason": self.rejected_reason,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Evidence:
        target = data.get("target")
        return cls(
            capability=str(data.get("capability") or ""),
            kind=str(data.get("kind") or ""),
            value=data.get("value"),
            observed_at=str(data.get("observed_at") or now_iso()),
            observer=str(data.get("observer") or "unknown"),
            target=Target.from_dict(target) if isinstance(target, Mapping) else None,
            units=str(data.get("units") or ""),
            artifact_ref=str(data.get("artifact_ref") or ""),
            provenance=str(data.get("provenance") or ""),
            sensitivity=str(data.get("sensitivity") or "public"),
            rejected_reason=str(data.get("rejected_reason") or ""),
            evidence_id=str(data.get("evidence_id") or new_id("ev")),
        )


@dataclass(frozen=True)
class GoalResult:
    """A verifier verdict. Only ``VERIFIED`` may be reported as done."""

    goal_id: str
    status: GoalStatus
    reason: str = ""
    evidence_ids: tuple[str, ...] = ()
    facts: tuple[str, ...] = ()
    decided_at: str = field(default_factory=now_iso)

    @property
    def ok(self) -> bool:
        return self.status is GoalStatus.VERIFIED

    def to_dict(self) -> dict[str, Any]:
        return {
            "goal_id": self.goal_id,
            "status": self.status.value,
            "reason": self.reason,
            "evidence_ids": list(self.evidence_ids),
            "facts": list(self.facts),
            "decided_at": self.decided_at,
        }


@dataclass(frozen=True)
class RunAggregate:
    """Whole-run verdict derived from per-goal verdicts."""

    run_id: str
    status: RunState
    results: tuple[GoalResult, ...] = ()
    missing: tuple[str, ...] = ()
    explanation: str = ""

    @property
    def is_success(self) -> bool:
        return self.status is RunState.COMPLETED

    def verified_facts(self) -> list[str]:
        return [fact for result in self.results if result.ok for fact in result.facts]

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "status": self.status.value,
            "results": [result.to_dict() for result in self.results],
            "missing": list(self.missing),
            "explanation": self.explanation,
            "is_success": self.is_success,
            "verified_facts": self.verified_facts(),
        }


# --------------------------------------------------------------------------- #
# capability, approval, delivery
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Capability:
    """A declared, policy-filtered thing the system can do."""

    name: str
    version: str = "1"
    description: str = ""
    input_schema: dict[str, Any] = field(default_factory=dict)
    output_schema: dict[str, Any] = field(default_factory=dict)
    effect_class: EffectClass = EffectClass.READ
    permissions: tuple[str, ...] = ()
    available: bool = True
    unavailable_reason: str = ""
    expected_cost: str = "low"
    timeout_seconds: float = 30.0
    retry_class: str = "none"
    verifier: str = ""
    compensating_action: str = ""
    redaction: tuple[str, ...] = ()

    @property
    def mutating(self) -> bool:
        return self.effect_class is not EffectClass.READ

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "input_schema": self.input_schema,
            "output_schema": self.output_schema,
            "effect_class": self.effect_class.value,
            "permissions": list(self.permissions),
            "available": self.available,
            "unavailable_reason": self.unavailable_reason,
            "expected_cost": self.expected_cost,
            "timeout_seconds": self.timeout_seconds,
            "retry_class": self.retry_class,
            "verifier": self.verifier,
            "compensating_action": self.compensating_action,
            "redaction": list(self.redaction),
        }


_SAFETY_TO_EFFECT = {
    "safe": EffectClass.READ,
    "caution": EffectClass.REVERSIBLE_WRITE,
    "dangerous": EffectClass.IRREVERSIBLE_WRITE,
}


def capability_from_tool_spec(spec: Any, *, verifier: str = "") -> Capability:
    """Map a legacy ``plugin.ToolSpec`` onto a ``Capability``.

    Keeps the existing registry untouched: this is a read-only projection used
    by the planner menu and the verifier registry.
    """
    name = str(getattr(spec, "name", "") or "")
    safety = str(getattr(spec, "safety", "safe") or "safe")
    parameters = getattr(spec, "parameters", None)
    return Capability(
        name=name,
        description=str(getattr(spec, "description", "") or ""),
        input_schema=dict(parameters) if isinstance(parameters, Mapping) else {},
        effect_class=_SAFETY_TO_EFFECT.get(safety, EffectClass.REVERSIBLE_WRITE),
        verifier=verifier,
    )


@dataclass(frozen=True)
class Approval:
    """Single-use authorisation bound to one exact effect."""

    principal: str
    channel: str
    run_id: str
    goal_id: str
    action: str
    target_digest: str
    arguments_digest: str
    expires_at: str
    nonce: str = field(default_factory=lambda: uuid.uuid4().hex)
    approval_id: str = field(default_factory=lambda: new_id("ap"))
    consumed_at: str = ""

    @classmethod
    def issue(
        cls,
        *,
        principal: str,
        channel: str,
        run_id: str,
        goal: GoalSpec,
        arguments: Mapping[str, Any],
        ttl_seconds: float = 300.0,
    ) -> Approval:
        issued = datetime.now(timezone.utc)
        expires = issued.timestamp() + max(1.0, float(ttl_seconds))
        return cls(
            principal=principal,
            channel=channel,
            run_id=run_id,
            goal_id=goal.goal_id,
            action=goal.action,
            target_digest=goal.target.digest() if goal.target else "",
            arguments_digest=canonical_digest(dict(arguments)),
            expires_at=datetime.fromtimestamp(expires, timezone.utc).isoformat(),
        )

    def expired(self, reference: str | None = None) -> bool:
        age = _seconds_between(self.expires_at, reference or now_iso())
        # age is (now - expires); positive means now is past expiry.
        return age is None or age >= 0

    def matches(
        self,
        goal: GoalSpec,
        arguments: Mapping[str, Any],
        *,
        principal: str | None = None,
        reference: str | None = None,
    ) -> bool:
        """Whether this approval still authorises exactly this effect."""
        if self.consumed_at or self.expired(reference):
            return False
        if principal is not None and principal != self.principal:
            return False
        if goal.goal_id != self.goal_id or goal.action != self.action:
            return False
        target_digest = goal.target.digest() if goal.target else ""
        if target_digest != self.target_digest:
            return False
        return canonical_digest(dict(arguments)) == self.arguments_digest

    def consume(self, reference: str | None = None) -> Approval:
        return Approval(
            principal=self.principal,
            channel=self.channel,
            run_id=self.run_id,
            goal_id=self.goal_id,
            action=self.action,
            target_digest=self.target_digest,
            arguments_digest=self.arguments_digest,
            expires_at=self.expires_at,
            nonce=self.nonce,
            approval_id=self.approval_id,
            consumed_at=reference or now_iso(),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "approval_id": self.approval_id,
            "principal": self.principal,
            "channel": self.channel,
            "run_id": self.run_id,
            "goal_id": self.goal_id,
            "action": self.action,
            "target_digest": self.target_digest,
            "arguments_digest": self.arguments_digest,
            "expires_at": self.expires_at,
            "nonce": self.nonce,
            "consumed_at": self.consumed_at,
        }


@dataclass
class Delivery:
    """Outbound message state. Never conflated with goal success."""

    recipient: str
    channel: str
    dedupe_key: str
    run_id: str = ""
    response_version: int = 1
    state: DeliveryState = DeliveryState.QUEUED
    attempts: int = 0
    provider_ref: str = ""
    last_ack: str = ""
    terminal_reason: str = ""
    outbox_id: str = field(default_factory=lambda: new_id("out"))

    def mark_accepted(self, provider_ref: str = "", at: str | None = None) -> Delivery:
        self.attempts += 1
        self.provider_ref = provider_ref or self.provider_ref
        self.state = DeliveryState.ACCEPTED
        self.last_ack = at or now_iso()
        return self

    def mark_delivered(self, provider_ref: str = "", at: str | None = None) -> Delivery:
        self.provider_ref = provider_ref or self.provider_ref
        self.state = DeliveryState.DELIVERED
        self.last_ack = at or now_iso()
        return self

    def mark_unknown(self, reason: str, at: str | None = None) -> Delivery:
        """A timeout after submission. Never recorded as ``FAILED``."""
        self.attempts += 1
        self.state = DeliveryState.UNKNOWN
        self.terminal_reason = reason
        self.last_ack = at or now_iso()
        return self

    def mark_failed(self, reason: str, at: str | None = None) -> Delivery:
        self.attempts += 1
        self.state = DeliveryState.FAILED
        self.terminal_reason = reason
        self.last_ack = at or now_iso()
        return self

    @property
    def resend_allowed(self) -> bool:
        """Only a definitely-failed send may be retried blindly."""
        return self.state is DeliveryState.FAILED

    def to_dict(self) -> dict[str, Any]:
        return {
            "outbox_id": self.outbox_id,
            "run_id": self.run_id,
            "response_version": self.response_version,
            "recipient": self.recipient,
            "channel": self.channel,
            "dedupe_key": self.dedupe_key,
            "state": self.state.value,
            "attempts": self.attempts,
            "provider_ref": self.provider_ref,
            "last_ack": self.last_ack,
            "terminal_reason": self.terminal_reason,
            "resend_allowed": self.resend_allowed,
        }


# --------------------------------------------------------------------------- #
# legacy projection
# --------------------------------------------------------------------------- #

_STEP_STATE_MAP = {
    "pending": "pending",
    "running": "executing",
    "done": "done",
    "awaiting_approval": "waiting_for_approval",
    "failed": "failed",
    "skipped": "skipped",
}

_RUN_STATE_MAP = {
    "planned": RunState.PLANNING,
    "running": RunState.EXECUTING,
    "awaiting_approval": RunState.WAITING_FOR_APPROVAL,
    "completed": RunState.COMPLETED,
    "failed": RunState.FAILED,
    "cancelled": RunState.CANCELLED,
}


def step_state_map() -> dict[str, str]:
    """Copy of the legacy step-status projection table."""
    return dict(_STEP_STATE_MAP)


def run_state_from_worklist(run: Any) -> RunState:
    """Project a legacy ``WorklistRun.status`` onto a ``RunState``.

    Legacy ``completed`` is intentionally *not* trusted: it is a planner claim,
    not a verified verdict. Callers must re-derive success through a verifier.
    """
    status = str(getattr(run, "status", "") or "").lower()
    return _RUN_STATE_MAP.get(status, RunState.PLANNING)


def snapshot_from_worklist(run: Any) -> dict[str, Any]:
    """Serialise a legacy run into the durable-snapshot shape.

    Additive only: nothing here mutates the orchestrator's own ``to_dict``.
    """
    steps: list[dict[str, Any]] = []
    for step in getattr(run, "steps", ()) or ():
        raw = str(getattr(step, "status", "pending") or "pending")
        steps.append(
            {
                "step_id": getattr(step, "id", 0),
                "title": getattr(step, "title", ""),
                "tool": getattr(step, "tool", ""),
                "arguments": dict(getattr(step, "arguments", {}) or {}),
                "state": _STEP_STATE_MAP.get(raw, raw),
                "legacy_status": raw,
                "error": getattr(step, "error", None),
                "duration_ms": getattr(step, "duration_ms", 0.0),
                "repair_attempted": bool(getattr(step, "repair_attempted", False)),
            }
        )
    return {
        "run_id": str(getattr(run, "run_id", "") or ""),
        "session_id": str(getattr(run, "session_id", "") or ""),
        "goal": str(getattr(run, "goal", "") or ""),
        "state": run_state_from_worklist(run).value,
        "legacy_status": str(getattr(run, "status", "") or ""),
        "steps": steps,
        "created_at": getattr(run, "created_at", 0.0),
        "sent_at": getattr(run, "sent_at", ""),
        "replied_at": getattr(run, "replied_at", ""),
        "errors": list(getattr(run, "errors", ()) or ()),
        "degraded_reason": getattr(run, "degraded_reason", None),
    }


def evidence_index(evidence: Iterable[Evidence]) -> dict[str, Evidence]:
    """Map ``evidence_id -> Evidence`` for citation lookups."""
    return {item.evidence_id: item for item in evidence}


def filter_usable(
    evidence: Sequence[Evidence],
    *,
    kinds: Sequence[str] | None = None,
    target: Target | None = None,
    max_age_seconds: float | None = None,
    reference: str | None = None,
) -> list[Evidence]:
    """Select evidence that is unrejected, matching and still fresh."""
    wanted = set(kinds or ())
    selected: list[Evidence] = []
    for item in evidence:
        if not item.usable:
            continue
        if wanted and item.kind not in wanted:
            continue
        if target is not None and not target.same_identity(item.target):
            continue
        if max_age_seconds is not None and not item.is_fresh(max_age_seconds, reference):
            continue
        selected.append(item)
    return selected

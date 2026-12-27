"""Core worklist dataclasses and exception types for jarvis_one.platform.orchestrator."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from ..dynamic.contracts import CONTRACT_VERSION


@dataclass
class WorklistStep:
    id: int
    title: str
    tool: str
    arguments: dict[str, Any] = field(default_factory=dict)
    safety: str = "safe"
    status: str = "pending"  # pending | running | done | awaiting_approval | failed | skipped
    result: Any = None
    error: Optional[str] = None
    duration_ms: float = 0.0
    repair_attempted: bool = False
    diagnosis_id: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "tool": self.tool,
            "arguments": self.arguments,
            "safety": self.safety,
            "status": self.status,
            "result": self.result,
            "error": self.error,
            "duration_ms": round(self.duration_ms, 1),
            "repair_attempted": self.repair_attempted,
            "diagnosis_id": self.diagnosis_id,
        }


class RunNotResumableError(ValueError):
    """Raised when a caller attempts to resume a terminally cancelled run."""


@dataclass
class WorklistRun:
    run_id: str
    session_id: str
    goal: str
    intent: str = "action"
    goal_summary: str = ""
    status: str = "planned"  # planned | running | awaiting_approval | paused | completed | failed | cancelled
    pause_requested: bool = False
    steps: list[WorklistStep] = field(default_factory=list)
    final_answer: str = ""
    pending_step_id: Optional[int] = None
    backend_used: Optional[str] = None
    model_used: Optional[str] = None
    thinking: str = ""
    trace: list[dict[str, Any]] = field(default_factory=list)
    available: bool = True
    degraded_reason: Optional[str] = None
    errors: list[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    sent_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    replied_at: str = ""
    auto_approve_caution: bool = False
    approved_dangerous: bool = False
    delete_only_approval: bool = False
    forbidden_tools: tuple[str, ...] = ()
    forbidden_prefixes: tuple[str, ...] = ()
    forbid_dangerous: bool = False
    max_steps_limit: int = 40
    max_replans: int = 1
    _replans_used: int = 0
    _stalled_replans: int = 0
    history: list[dict[str, str]] = field(default_factory=list, repr=False)
    blackboard: dict[str, Any] = field(
        default_factory=lambda: {"artifacts": [], "notes": [], "agents_used": []},
        repr=False,
    )
    _approved_step_ids: set[int] = field(default_factory=set, repr=False)
    # D02–D09 dynamic engine state (all per-run; checkpoints migrate old runs).
    contract_version: int = CONTRACT_VERSION
    run_context: dict[str, Any] = field(default_factory=dict)
    goals: list[dict[str, Any]] = field(default_factory=list)
    observations: list[dict[str, Any]] = field(default_factory=list)
    outcomes: list[dict[str, Any]] = field(default_factory=list)
    public_events: list[dict[str, Any]] = field(default_factory=list)
    deliveries: list[dict[str, Any]] = field(default_factory=list)
    intent_shadow: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        pending_step = None
        if self.pending_step_id is not None:
            for step in self.steps:
                if step.id == self.pending_step_id:
                    pending_step = step.to_dict()
                    break
        return {
            "run_id": self.run_id,
            "session_id": self.session_id,
            "goal": self.goal,
            "intent": self.intent,
            "goal_summary": self.goal_summary,
            "status": self.status,
            "pause_requested": self.pause_requested,
            "steps": [step.to_dict() for step in self.steps],
            "pending_step_id": self.pending_step_id,
            "pending_step": pending_step,
            "final_answer": self.final_answer,
            "backend": self.backend_used,
            "model": self.model_used,
            "thinking": self.thinking,
            "trace": list(self.trace[-120:]),
            "available": self.available,
            "degraded_reason": self.degraded_reason,
            "errors": list(self.errors),
            "agents_used": list(self.blackboard.get("agents_used") or []),
            "blackboard": {
                "agents_used": list(self.blackboard.get("agents_used") or []),
                "found_files": list(self.blackboard.get("found_files") or [])[:12],
                "artifacts": list(self.blackboard.get("artifacts") or [])[:12],
                "notes": list(self.blackboard.get("notes") or [])[-12:],
                "failed_approaches": list(self.blackboard.get("failed_approaches") or [])[-10:],
                "direct_reply": bool(self.blackboard.get("direct_reply")),
                "xray": dict(self.blackboard.get("xray") or {}),
            },
            "sent_at": self.sent_at,
            "replied_at": self.replied_at or self.sent_at,
            "contract_version": self.contract_version,
            "run_context": dict(self.run_context or {}),
            "goals": list(self.goals[-16:]),
            "observations": list(self.observations[-96:]),
            "outcomes": list(self.outcomes[-16:]),
            "public_events": list(self.public_events[-200:]),
            "deliveries": list(self.deliveries[-16:]),
            "intent_shadow": dict(self.intent_shadow or {}),
        }

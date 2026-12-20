"""Runtime composition root for the dynamic execution engine (D02–D09).

Holds one :class:`CapabilityRegistry` per orchestrator and constructs the
per-request collaborators (evidence evaluator, action policy, trace recorder,
intent router, backward planner, recovery manager and conversation workspace
store).  All mutable per-request state lives in the contracts passed through
:class:`~jarvis_one.platform.dynamic.contracts.RunContext` and ``WorklistRun``
fields — never in module-level or shared instance globals.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

from .capabilities import CapabilityRegistry
from .contracts import (
    GoalMode,
    GoalSpec,
    ProgressBudget,
    RunContext,
)
from .conversation import ConversationWorkspace, WorkspaceStore
from .evidence import EvidenceEvaluator, EvidenceLedger, ObservationRecorder
from .intent import IntentExtraction, IntentRouter
from .planner import BackwardPlanner, PlannerLimits, RecoveryManager
from .policy import ActionPolicy
from .trace import TraceRecorder

_ALLOWED_MODES = ("off", "shadow", "enforce")
_PLANNER_MODES = ("off", "shadow", "assist")

_PRONOUN_MENTIONS = frozenset(
    {
        "",
        "it",
        "its",
        "that",
        "this",
        "them",
        "they",
        "the app",
        "the application",
        "the window",
        "the program",
        "the package",
        "the file",
        "the folder",
        "the same one",
        "that one",
        "this one",
    }
)

_CORRECTION_TURN_RE = re.compile(
    r"^\s*(?:no[,\s]+)?(?:"
    r"that'?s\s+wrong|wrong\s+(?:one|app|window|file|package)|i\s+mean|"
    r"not\s+(?:that|this|the\s+one)|the\s+other\s+(?:one|app|window|file|package)|"
    r"actually[,\s]+(?:i\s+meant|use\s+the\s+other)"
    r")\b",
    re.IGNORECASE,
)


def _norm_mode(value: Any, default: str, allowed: Sequence[str]) -> str:
    text = str(value if value is not None else "").strip().lower()
    return text if text in allowed else default


def _bounded_int(value: Any, default: int, *, lo: int, hi: int) -> int:
    try:
        num = int(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, num))


def _bounded_float(value: Any, default: float, *, lo: float, hi: float) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if num != num or num <= 0:  # NaN or non-positive
        return default
    return max(lo, min(hi, num))


@dataclass(frozen=True)
class DynamicSettings:
    """Feature-switch configuration read from ``orchestrator.dynamic`` config."""

    intent_mode: str = "shadow"  # off | shadow | enforce
    evidence_mode: str = "enforce"  # off | shadow | enforce
    policy_mode: str = "enforce"  # off | shadow | enforce
    planner_mode: str = "assist"  # off | shadow | assist
    conversation_mode: str = "enforce"  # off | shadow | enforce
    deadline_seconds: float = 240.0
    max_steps: int = 8
    max_repairs: int = 2
    max_alternatives: int = 1
    max_ui_batch: int = 5

    @classmethod
    def from_settings(cls, settings: Optional[Mapping[str, Any]]) -> "DynamicSettings":
        raw_cfg: Mapping[str, Any] = {}
        if isinstance(settings, Mapping):
            for key in ("dynamic", "dynamic_agent"):
                candidate = settings.get(key)
                if isinstance(candidate, Mapping):
                    raw_cfg = {**raw_cfg, **candidate}
            # Accept nested under "orchestrator": {"dynamic": {...}} too.
            orch = settings.get("orchestrator")
            if isinstance(orch, Mapping) and isinstance(orch.get("dynamic"), Mapping):
                raw_cfg = {**raw_cfg, **orch["dynamic"]}
        raw_intent = raw_cfg.get("intent_mode", raw_cfg.get("intent"))
        raw_evidence = raw_cfg.get("evidence_mode", raw_cfg.get("evidence"))
        raw_policy = raw_cfg.get("policy_mode", raw_cfg.get("policy"))
        raw_planner = raw_cfg.get("planner_mode", raw_cfg.get("planner"))
        raw_conv = raw_cfg.get("conversation_mode", raw_cfg.get("conversation"))
        # A single top-level "mode" can switch the whole engine.
        global_mode = _norm_mode(raw_cfg.get("mode"), "", _ALLOWED_MODES)
        return cls(
            intent_mode=_norm_mode(raw_intent, global_mode or "shadow", _ALLOWED_MODES),
            evidence_mode=_norm_mode(raw_evidence, global_mode or "enforce", _ALLOWED_MODES),
            policy_mode=_norm_mode(raw_policy, global_mode or "enforce", _ALLOWED_MODES),
            planner_mode=_norm_mode(raw_planner, "assist" if not global_mode else ("off" if global_mode == "off" else ("shadow" if global_mode == "shadow" else "assist")), _PLANNER_MODES),
            conversation_mode=_norm_mode(raw_conv, global_mode or "enforce", _ALLOWED_MODES),
            deadline_seconds=_bounded_float(raw_cfg.get("deadline_seconds"), 240.0, lo=5.0, hi=3600.0),
            max_steps=_bounded_int(raw_cfg.get("max_steps"), 8, lo=1, hi=250),
            max_repairs=_bounded_int(raw_cfg.get("max_repairs"), 2, lo=0, hi=20),
            max_alternatives=_bounded_int(raw_cfg.get("max_alternatives"), 1, lo=0, hi=10),
            max_ui_batch=_bounded_int(raw_cfg.get("max_ui_batch"), 5, lo=1, hi=20),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "intent_mode": self.intent_mode,
            "evidence_mode": self.evidence_mode,
            "policy_mode": self.policy_mode,
            "planner_mode": self.planner_mode,
            "conversation_mode": self.conversation_mode,
            "deadline_seconds": self.deadline_seconds,
            "max_steps": self.max_steps,
            "max_repairs": self.max_repairs,
            "max_alternatives": self.max_alternatives,
            "max_ui_batch": self.max_ui_batch,
        }


class DynamicRuntime:
    """Owns dynamic-engine collaborators for one :class:`WorklistOrchestrator`."""

    def __init__(
        self,
        *,
        settings: Optional[Mapping[str, Any]] = None,
        checkpoint_dir: Optional[Path] = None,
        isolated: bool = False,
    ) -> None:
        self.settings = DynamicSettings.from_settings(settings)
        self.registry = CapabilityRegistry()
        self.recorder = ObservationRecorder(self.registry)
        self.evaluator = EvidenceEvaluator(self.registry)
        self.policy = ActionPolicy(self.registry, max_ui_batch=self.settings.max_ui_batch)
        self.intent_router = IntentRouter(mode=self.settings.intent_mode)
        self.planner = BackwardPlanner(self.registry)
        self.recovery = RecoveryManager(self.registry)
        self.revision: str = ""
        db_path: Optional[Path] = None
        if checkpoint_dir is not None and isolated:
            db_path = Path(checkpoint_dir) / "dynamic_workspace.sqlite"
        self.workspace_store = WorkspaceStore(db_path=db_path)

    # ── catalog sync ────────────────────────────────────────────────────────
    def sync(
        self,
        catalog: Sequence[Mapping[str, Any]],
        tool_specs: Optional[Mapping[str, Any]] = None,
    ) -> str:
        self.revision = self.registry.sync_from_catalog(catalog, tool_specs)
        self.policy = ActionPolicy(self.registry, max_ui_batch=self.settings.max_ui_batch)
        return self.revision

    def public_capabilities(self) -> dict[str, Any]:
        return {
            "revision": self.registry.revision or self.revision,
            "platform": self.registry.platform,
            "settings": self.settings.to_dict(),
            **self.registry.public_catalog(),
        }

    # ── per-request builders ────────────────────────────────────────────────
    def new_context(
        self,
        *,
        run_id: str,
        session_id: str,
        principal_id: str = "owner",
        channel: str = "console",
        source_message_id: Optional[str] = None,
        max_steps: int = 8,
        max_replans: int = 12,
        deadline_seconds: Optional[float] = None,
        forbidden_tools: Sequence[str] = (),
        forbidden_prefixes: Sequence[str] = (),
        forbid_dangerous: bool = False,
        auto_approve_caution: bool = False,
        approved_dangerous: bool = False,
        delete_only_approval: bool = False,
    ) -> RunContext:
        budgets = ProgressBudget(
            max_steps=max(1, min(int(max_steps or self.settings.max_steps), 250)),
            max_repairs=self.settings.max_repairs,
            max_alternatives=self.settings.max_alternatives,
            max_ui_batch=self.settings.max_ui_batch,
            max_replans=max(0, min(int(max_replans or 12), 100)),
        )
        return RunContext.for_request(
            run_id=run_id,
            session_id=session_id,
            channel=channel or "console",
            principal_id=principal_id or "owner",
            source_message_id=source_message_id,
            budgets=budgets,
            deadline_seconds=float(deadline_seconds or self.settings.deadline_seconds),
            dynamic_mode=(
                "enforce"
                if "enforce" in (self.settings.intent_mode, self.settings.evidence_mode, self.settings.policy_mode)
                else ("shadow" if "shadow" in (self.settings.intent_mode, self.settings.evidence_mode, self.settings.policy_mode) else "off")
            ),
            forbidden_tools=[str(x) for x in list(forbidden_tools or ())[:256]],
            forbidden_prefixes=[str(x) for x in list(forbidden_prefixes or ())[:64]],
            forbid_dangerous=bool(forbid_dangerous),
            auto_approve_caution=bool(auto_approve_caution),
            approved_dangerous=bool(approved_dangerous),
            delete_only_approval=bool(delete_only_approval),
            catalog_revision=str(self.registry.revision or self.revision or ""),
        )

    def planner_limits(self, ctx: Optional[RunContext] = None) -> PlannerLimits:
        limits = PlannerLimits.from_context(ctx)
        if ctx is None:
            return PlannerLimits(
                max_steps=self.settings.max_steps,
                max_repairs=self.settings.max_repairs,
                max_alternatives=self.settings.max_alternatives,
                max_ui_batch=self.settings.max_ui_batch,
            )
        return limits

    def new_trace(
        self,
        *,
        run_id: str,
        session_id: str,
        message_id: Optional[str] = None,
        persister: Optional[Any] = None,
    ) -> TraceRecorder:
        recorder = TraceRecorder(run_id=run_id, session_id=session_id, message_id=message_id)
        if persister is not None:
            recorder.set_persister(persister)
        return recorder

    def workspace(self, principal_id: str, session_id: str) -> ConversationWorkspace:
        return self.workspace_store.get(principal_id or "owner", session_id or "default")

    def save_workspace(self, workspace: ConversationWorkspace) -> None:
        self.workspace_store.save(workspace)

    def extract_shadow(
        self,
        goal_text: str,
        *,
        eligible: Optional[Iterable[str]] = None,
        forbidden: Iterable[str] = (),
        forbid_dangerous: bool = False,
    ) -> IntentExtraction:
        return self.intent_router.extract_shadow(
            goal_text,
            registry=self.registry,
            eligible=eligible,
            forbidden=forbidden,
            forbid_dangerous=forbid_dangerous,
        )

    def record_observations(
        self,
        *,
        run_id: str,
        tool_name: str,
        arguments: Mapping[str, Any],
        result: Any,
        step_id: Optional[int] = None,
        target_override: str = "",
    ):
        return self.recorder.record_tool_step(
            run_id=run_id,
            tool_name=tool_name,
            arguments=arguments,
            result=result,
            step_id=step_id,
            target_override=target_override,
        )

    def evaluate(
        self,
        goals: Sequence[GoalSpec],
        observations: Iterable[Mapping[str, Any]],
        *,
        step_records: Sequence[Any] = (),
        ctx: Optional[RunContext] = None,
        eligible: Optional[Iterable[str]] = None,
        forbidden: Iterable[str] = (),
        forbid_dangerous: bool = False,
        cancelled: bool = False,
        waiting: bool = False,
        intent: str = "action",
        now: Optional[float] = None,
    ):
        ledger = EvidenceLedger.from_dicts(observations)
        return self.evaluator.evaluate(
            goals,
            ledger,
            step_records=step_records,
            ctx=ctx,
            eligible=eligible,
            forbidden=forbidden,
            forbid_dangerous=forbid_dangerous,
            cancelled=cancelled,
            waiting=waiting,
            intent=intent,
            now=now,
        )


# ── conversation helpers ────────────────────────────────────────────────────


def is_correction_turn(text: str) -> bool:
    return bool(_CORRECTION_TURN_RE.search(str(text or "")))


def apply_workspace_correction(
    workspace: ConversationWorkspace,
    text: str,
    *,
    now: Optional[float] = None,
) -> bool:
    """Record a user correction and invalidate stale goals/approvals/bindings."""
    if not is_correction_turn(text):
        return False
    workspace.record_correction(text, global_invalidation=True, now=now)
    return True


def resolve_goal_references(
    goals: Sequence[GoalSpec],
    workspace: ConversationWorkspace,
    *,
    quoted_message_id: Optional[str] = None,
    now: Optional[float] = None,
) -> tuple[list[GoalSpec], list[str]]:
    """Resolve pronoun/empty targets from this session's workspace only.

    Explicit target names are never overridden by recency.  Unresolved
    references return clarification questions instead of guessing.
    """
    resolved_goals: list[GoalSpec] = []
    questions: list[str] = []
    for goal in goals:
        subject = goal.subject
        if subject is None or goal.subject_class in {"generic", "network_measurement", "measurement"}:
            resolved_goals.append(goal)
            continue
        mention = str(subject.display_name or subject.canonical_id or "").strip()
        looks_pronoun = mention.casefold() in _PRONOUN_MENTIONS
        if not looks_pronoun and not quoted_message_id:
            resolved_goals.append(goal)
            continue
        resolution = workspace.resolve_reference(
            "" if looks_pronoun else mention,
            compatible_kinds=(goal.subject_class,),
            quoted_message_id=quoted_message_id if (looks_pronoun or quoted_message_id) else None,
            now=now,
        )
        if resolution.success and resolution.entity is not None:
            resolved_goals.append(goal.model_copy(update={"subject": resolution.entity}))
        else:
            resolved_goals.append(goal)
            if resolution.question:
                questions.append(resolution.question)
    return resolved_goals, questions


def parse_goal_dicts(rows: Iterable[Mapping[str, Any]]) -> list[GoalSpec]:
    goals: list[GoalSpec] = []
    for row in rows or ():
        try:
            goals.append(GoalSpec.model_validate(dict(row)))
        except Exception:  # noqa: BLE001
            continue
    return goals


def goal_summary_for_trace(goals: Sequence[GoalSpec]) -> str:
    parts: list[str] = []
    for goal in goals[:3]:
        target = ""
        if goal.subject is not None:
            target = goal.subject.display_name or goal.subject.canonical_id
        piece = goal.desired_relation or goal.mode.value
        if target:
            piece = f"{goal.subject_class} '{target}': {piece}"
        if goal.desired_value not in (None, ""):
            piece += f" -> {goal.desired_value}"
        parts.append(piece[:120])
    return "; ".join(parts)


__all__ = [
    "DynamicRuntime",
    "DynamicSettings",
    "apply_workspace_correction",
    "goal_summary_for_trace",
    "is_correction_turn",
    "parse_goal_dicts",
    "resolve_goal_references",
]

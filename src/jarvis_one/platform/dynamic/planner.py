"""Backward evidence planning, resource locks and bounded recovery (D08).

Planning starts from the *required evidence* of each goal and resolves producing
capabilities backwards through the capability registry.  A capability that only
initiates an operation gets its verifier as a required successor.  Recovery is
bounded and repairs only the unresolved dependency, preserving verified work.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Iterable, Literal, Mapping, Optional, Sequence

from .capabilities import CapabilityRecord, CapabilityRegistry, EvidenceChain
from .contracts import (
    CapabilityGap,
    EffectClass,
    EvidenceType,
    GoalMode,
    GoalSpec,
    PlanResult,
    PlanStep,
    RunContext,
)
from .evidence import GoalBinder


@dataclass
class PlannerLimits:
    max_steps: int = 8
    max_repairs: int = 2
    max_alternatives: int = 1
    max_ui_batch: int = 5
    poll_expiry_seconds: float = 120.0

    @classmethod
    def from_context(cls, ctx: Optional[RunContext]) -> "PlannerLimits":
        if ctx is None:
            return cls()
        b = ctx.budgets
        return cls(
            max_steps=int(b.max_steps),
            max_repairs=int(b.max_repairs),
            max_alternatives=int(b.max_alternatives),
            max_ui_batch=int(b.max_ui_batch),
        )


@dataclass
class BudgetState:
    limits: PlannerLimits = field(default_factory=PlannerLimits)
    steps_used: int = 0
    repairs_used: int = 0
    alternatives_used: int = 0

    def can_add_step(self) -> bool:
        return self.steps_used < self.limits.max_steps

    def can_repair(self) -> bool:
        return self.repairs_used < self.limits.max_repairs

    def can_alternative(self) -> bool:
        return self.alternatives_used < self.limits.max_alternatives

    def consume_repair(self) -> None:
        self.repairs_used += 1

    def consume_alternative(self) -> None:
        self.alternatives_used += 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "steps_used": self.steps_used,
            "repairs_used": self.repairs_used,
            "alternatives_used": self.alternatives_used,
            "max_steps": self.limits.max_steps,
            "max_repairs": self.limits.max_repairs,
            "max_alternatives": self.limits.max_alternatives,
        }


# ── Resource locks ──────────────────────────────────────────────────────────


def resource_key(rec: Optional[CapabilityRecord], arguments: Mapping[str, Any]) -> Optional[str]:
    """Return the resource a step mutates, or ``None`` for parallel-safe reads."""
    if rec is None:
        return None
    if rec.spec.effect_class is EffectClass.OBSERVE:
        return None
    args = arguments or {}
    for key in ("path", "dst", "target", "app", "to", "query", "pid", "name"):
        val = args.get(key)
        if isinstance(val, (str, int, float)) and str(val).strip():
            return f"{rec.spec.changes[0] if rec.spec.changes else rec.category}:{str(val).strip().casefold()}"
    if rec.spec.changes:
        return f"{rec.spec.changes[0]}:*"
    return f"{rec.capability_id}:*"


class ResourceLockTable:
    """Serializers writes to the same resource; independent reads stay parallel."""

    def __init__(self) -> None:
        self._locks: dict[str, asyncio.Lock] = {}

    def lock_for(self, resource: Optional[str]) -> Optional[asyncio.Lock]:
        if not resource:
            return None
        lock = self._locks.get(resource)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[resource] = lock
        return lock

    def execution_waves(
        self,
        steps: Sequence[Mapping[str, Any]],
        registry: CapabilityRegistry,
    ) -> list[list[int]]:
        """Group step indexes into waves: independent reads in one wave, same-resource writes ordered."""
        waves: list[list[int]] = []
        busy_resources: set[str] = set()
        current: list[int] = []
        for idx, step in enumerate(steps):
            cid = str(step.get("tool") or step.get("capability_id") or "")
            rec = registry.get(cid)
            args = step.get("arguments") if isinstance(step.get("arguments"), Mapping) else {}
            res = resource_key(rec, args)
            if res is not None and res in busy_resources:
                if current:
                    waves.append(current)
                    current = []
                busy_resources = set()
            current.append(idx)
            if res is not None:
                busy_resources.add(res)
        if current:
            waves.append(current)
        return waves


# ── Backward planning ───────────────────────────────────────────────────────


@dataclass
class BackwardPlan:
    goals: list[GoalSpec] = field(default_factory=list)
    steps: list[PlanStep] = field(default_factory=list)
    chains: dict[str, EvidenceChain] = field(default_factory=dict)
    gaps: list[CapabilityGap] = field(default_factory=list)
    covered_goal_ids: list[str] = field(default_factory=list)
    blocked_goal_ids: list[str] = field(default_factory=list)
    diagnostic_steps: list[PlanStep] = field(default_factory=list)

    def to_plan_result(
        self,
        *,
        run_id: str = "",
        intent: str = "action",
        goal_summary: str = "",
        source: Literal["model", "server", "legacy"] = "server",
        catalog_revision: str = "",
    ) -> PlanResult:
        return PlanResult(
            run_id=run_id,
            intent="action" if self.steps else intent,  # type: ignore[arg-type]
            goal_summary=goal_summary or ("; ".join(g.source_text for g in self.goals[:3])[:300]),
            goals=list(self.goals),
            steps=list(self.steps),
            source=source,
            catalog_revision=catalog_revision,
            notes=[f"gap:{g.kind}:{g.evidence_type}" for g in self.gaps],
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "goals": [g.model_dump(mode="json") for g in self.goals],
            "steps": [s.model_dump(mode="json") for s in self.steps],
            "gaps": [g.model_dump(mode="json") for g in self.gaps],
            "covered_goal_ids": list(self.covered_goal_ids),
            "blocked_goal_ids": list(self.blocked_goal_ids),
            "diagnostic_steps": [s.model_dump(mode="json") for s in self.diagnostic_steps],
            "chains": {gid: chain.to_dict() for gid, chain in self.chains.items()},
        }


def _bind_arguments(rec: CapabilityRecord, goal: GoalSpec, bound_goal: Any) -> dict[str, Any]:
    args: dict[str, Any] = {}
    target = ""
    if goal.subject is not None:
        target = str(goal.subject.canonical_id or goal.subject.display_name or "").strip()
    entity_arg = rec.spec.entity_argument
    if entity_arg and target:
        if entity_arg == "argv":
            args["argv"] = [target]
        elif entity_arg == "pid":
            try:
                args["pid"] = int(target)
            except ValueError:
                args["pid"] = target
        else:
            args[entity_arg] = target
    if rec.capability_id == "system.apps_installed" and "query" not in args and target:
        args["query"] = target
    if rec.capability_id == "system.close_app" and "app" not in args and target:
        args["app"] = target
    return args


class BackwardPlanner:
    """Plans goal -> required evidence -> capabilities -> ordered steps."""

    def __init__(self, registry: CapabilityRegistry, binder: Optional[GoalBinder] = None) -> None:
        self.registry = registry
        self.binder = binder or GoalBinder(registry)

    def required_evidence_for(self, goal: GoalSpec) -> tuple[str, ...]:
        bound = self.binder.bind(goal)
        spec = bound.spec
        if spec is None:
            return tuple(goal.required_evidence)
        desired = str(goal.desired_value if goal.desired_value is not None else "").strip().casefold().replace(" ", "_")
        if goal.mode in {GoalMode.ACT, GoalMode.CONTROL, GoalMode.SCHEDULE}:
            effect_ev = spec.desired_effect_evidence.get(desired, spec.default_effect_evidence)
            if effect_ev:
                return (effect_ev,)
        return tuple(spec.required_evidence)

    def plan_goal(
        self,
        goal: GoalSpec,
        *,
        eligible: Optional[Iterable[str]] = None,
        forbidden: Iterable[str] = (),
        forbid_dangerous: bool = False,
    ) -> tuple[EvidenceChain, list[CapabilityGap]]:
        required = self.required_evidence_for(goal)
        if not required:
            return EvidenceChain(required=[]), []
        chain = self.registry.resolve_evidence_chain(
            required,
            eligible=eligible,
            forbidden=forbidden,
            forbid_dangerous=forbid_dangerous,
        )
        gaps = list(chain.gaps)
        # An action capability without a verification adapter cannot certify its effect.
        for cid in chain.order:
            rec = self.registry.get(cid)
            if rec is not None and rec.spec.effect_class is not EffectClass.OBSERVE and not rec.spec.verification_adapter:
                gaps.append(
                    CapabilityGap(
                        evidence_type=rec.spec.produces[0] if rec.spec.produces else rec.capability_id,
                        kind="unverified_capability",
                        detail=f"{cid} declares no verification path for its effect",
                        candidates=[cid],
                    )
                )
        return chain, gaps

    def plan(
        self,
        goals: Sequence[GoalSpec],
        *,
        eligible: Optional[Iterable[str]] = None,
        forbidden: Iterable[str] = (),
        forbid_dangerous: bool = False,
        limits: Optional[PlannerLimits] = None,
        existing_steps: Sequence[PlanStep] = (),
        max_steps: Optional[int] = None,
    ) -> BackwardPlan:
        lim = limits or PlannerLimits()
        cap = max(1, int(max_steps or lim.max_steps))
        result = BackwardPlan(goals=list(goals))
        step_by_capability: dict[str, PlanStep] = {s.capability_id: s for s in existing_steps}
        for step in existing_steps:
            result.steps.append(step)
        counter = len(result.steps)
        for goal in goals:
            chain, gaps = self.plan_goal(
                goal,
                eligible=eligible,
                forbidden=forbidden,
                forbid_dangerous=forbid_dangerous,
            )
            result.chains[goal.goal_id] = chain
            if gaps:
                result.gaps.extend(gaps)
                result.blocked_goal_ids.append(goal.goal_id)
                # Diagnostic observers are recorded separately and never presented as the requested effect.
                diag = self._diagnostic_steps(goal, eligible=eligible, forbidden=forbidden, forbid_dangerous=forbid_dangerous)
                result.diagnostic_steps.extend(diag)
                continue
            added_caps: list[str] = []
            added_step_ids: list[str] = []
            for cid in chain.order:
                rec = self.registry.get(cid)
                if rec is None:
                    continue
                if cid in step_by_capability:
                    existing = step_by_capability[cid]
                    if goal.goal_id not in existing.goal_ids and len(existing.goal_ids) < 16:
                        existing.goal_ids.append(goal.goal_id)
                    continue
                if counter >= cap:
                    result.gaps.append(
                        CapabilityGap(
                            evidence_type="step_budget",
                            kind="missing_information",
                            detail=f"plan exceeds step budget of {cap}",
                        )
                    )
                    result.blocked_goal_ids.append(goal.goal_id)
                    break
                counter += 1
                bound = self.binder.bind(goal)
                args = _bind_arguments(rec, goal, bound)
                expected = [
                    ev
                    for ev in (*rec.spec.produces, *rec.spec.observes)
                    if ev in chain.required or ev in rec.spec.produces
                ][:8]
                if not expected:
                    expected = list(rec.spec.produces[:8])
                step = PlanStep(
                    step_id=f"s{counter}",
                    goal_ids=[goal.goal_id],
                    capability_id=cid,
                    capability_version=rec.spec.version,
                    argument_bindings=args,
                    depends_on=list(added_step_ids[-2:]),
                    expected_evidence=expected,
                    timeout_seconds=float(rec.spec.timeout_seconds),
                    on_unsupported="block" if rec.unsupported_reason else "skip",
                )
                result.steps.append(step)
                step_by_capability[cid] = step
                added_caps.append(cid)
                added_step_ids.append(step.step_id)
            if goal.goal_id not in result.blocked_goal_ids:
                result.covered_goal_ids.append(goal.goal_id)
        return result

    def _diagnostic_steps(
        self,
        goal: GoalSpec,
        *,
        eligible: Optional[Iterable[str]] = None,
        forbidden: Iterable[str] = (),
        forbid_dangerous: bool = False,
    ) -> list[PlanStep]:
        """Read-only observations that establish the current state when no effector exists."""
        bound = self.binder.bind(goal)
        spec = bound.spec
        if spec is None:
            return []
        out: list[PlanStep] = []
        for idx, ev in enumerate(spec.required_evidence, start=1):
            candidates = [
                rec for rec in self.registry.producers_of(ev)
                if rec.available
                and rec.spec.effect_class is EffectClass.OBSERVE
                and (eligible is None or rec.capability_id in set(eligible))
                and rec.capability_id not in set(forbidden)
            ]
            if not candidates:
                continue
            rec = sorted(candidates, key=lambda r: r.spec.cost_estimate)[0]
            out.append(
                PlanStep(
                    step_id=f"diag{idx}",
                    goal_ids=[goal.goal_id],
                    capability_id=rec.capability_id,
                    capability_version=rec.spec.version,
                    argument_bindings=_bind_arguments(rec, goal, bound),
                    expected_evidence=[ev],
                    timeout_seconds=float(rec.spec.timeout_seconds),
                )
            )
        return out

    def append_missing_evidence_steps(
        self,
        goals: Sequence[GoalSpec],
        *,
        planned_tools: Sequence[str],
        eligible: Optional[Iterable[str]] = None,
        forbidden: Iterable[str] = (),
        forbid_dangerous: bool = False,
        max_new: int = 2,
        next_step_id: int = 1,
    ) -> tuple[list[PlanStep], list[CapabilityGap]]:
        """Return planner steps for required evidence not covered by planned tools.

        Only adds capabilities that are authorized, available and declared; when a
        required effect has no producer the gap is returned instead of a fabricated step.
        """
        added: list[PlanStep] = []
        gaps: list[CapabilityGap] = []
        planned = set(planned_tools)
        new_count = 0
        for goal in goals:
            bound = self.binder.bind(goal)
            if bound.spec is None:
                continue
            required = self.required_evidence_for(goal)
            if not required:
                continue
            chain = self.registry.resolve_evidence_chain(
                required, eligible=eligible, forbidden=forbidden, forbid_dangerous=forbid_dangerous
            )
            # Already covered by a planned step whose capability produces/observes required evidence?
            for ev in required:
                covered = False
                for tool in planned:
                    rec = self.registry.get(tool)
                    if rec is not None and (ev in rec.spec.produces or ev in rec.spec.observes):
                        covered = True
                        break
                if covered:
                    continue
                cid = chain.resolved.get(ev)
                if cid is None:
                    gaps.extend(g for g in chain.gaps if g.evidence_type == ev)
                    continue
                rec = self.registry.get(cid)
                if rec is None or new_count >= max_new:
                    continue
                if rec.capability_id in planned:
                    continue
                step = PlanStep(
                    step_id=f"p{next_step_id + new_count}",
                    goal_ids=[goal.goal_id],
                    capability_id=cid,
                    capability_version=rec.spec.version,
                    argument_bindings=_bind_arguments(rec, goal, bound),
                    expected_evidence=[ev],
                    timeout_seconds=float(rec.spec.timeout_seconds),
                )
                added.append(step)
                planned.add(cid)
                new_count += 1
        return added, gaps


# ── Bounded recovery ────────────────────────────────────────────────────────


FailureClass = Literal[
    "denied",
    "deadline",
    "transient",
    "unavailable",
    "invalid_input",
    "precondition",
    "not_found",
    "unknown",
]


def classify_failure(failure: str) -> FailureClass:
    text = str(failure or "").casefold()
    if any(k in text for k in ("denied", "forbidden", "restricted", "not permitted", "permission", "approval", "blocked by policy")):
        return "denied"
    if any(k in text for k in ("deadline", "timed out", "timeout")):
        return "deadline"
    if any(k in text for k in ("unavailable", "not available", "missing dependency", "disabled")):
        return "unavailable"
    if any(k in text for k in ("missing required", "invalid argument", "schema", "precondition failed")):
        return "invalid_input"
    if any(k in text for k in ("not found", "no such file", "does not exist")):
        return "not_found"
    if any(k in text for k in ("precondition",)):
        return "precondition"
    if any(k in text for k in ("temporar", "rate limit", "429", "502", "503", "connection reset", "busy")):
        return "transient"
    return "unknown"


@dataclass(frozen=True)
class RecoveryDecision:
    action: Literal[
        "retry_same",
        "change_strategy",
        "reconcile",
        "clarify",
        "stop_denied",
        "stop_budget",
        "stop_deadline",
        "stop_no_progress",
    ]
    reason: str
    failure_class: FailureClass
    alternative_capability: Optional[str] = None
    consume_repair: bool = False
    consume_alternative: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "reason": self.reason,
            "failure_class": self.failure_class,
            "alternative_capability": self.alternative_capability,
            "consume_repair": self.consume_repair,
            "consume_alternative": self.consume_alternative,
        }


class RecoveryManager:
    """Bounded recovery: safe retry, changed strategy, clarification or non-retriable stop."""

    def __init__(self, registry: CapabilityRegistry) -> None:
        self.registry = registry

    def alternatives_for(self, failed_capability: str, expected_evidence: Sequence[str], *, exclude: Iterable[str] = ()) -> Optional[str]:
        exclude_set = set(exclude or ()) | {failed_capability}
        for ev in expected_evidence:
            for rec in self.registry.producers_of(ev):
                if rec.capability_id in exclude_set or not rec.available:
                    continue
                if rec.unsupported_reason:
                    continue
                return rec.capability_id
        return None

    def decide(
        self,
        *,
        failure: str,
        capability_id: str,
        expected_evidence: Sequence[str] = (),
        budgets: Optional[BudgetState] = None,
        attempted: Iterable[str] = (),
        uncertain_effect: bool = False,
        now_expired: bool = False,
    ) -> RecoveryDecision:
        budgets = budgets or BudgetState()
        cls = classify_failure(failure)
        rec = self.registry.get(capability_id)
        if now_expired or cls == "deadline":
            return RecoveryDecision("stop_deadline", "deadline reached", cls)
        if cls == "denied":
            # A denial is never reinterpreted as permission to use another execution channel.
            return RecoveryDecision("stop_denied", "permission denied; do not bypass", cls)
        if uncertain_effect:
            return RecoveryDecision("reconcile", "effect may have happened; reconcile external state before retrying", cls)
        retry_class = rec.spec.retry_class.value if rec is not None else "none"
        attempted_set = set(attempted or ()) | {capability_id}
        if retry_class in {"transient", "idempotent", "provider_poll"} and budgets.can_repair():
            return RecoveryDecision(
                "retry_same",
                f"retry same capability ({retry_class})",
                cls,
                consume_repair=True,
            )
        alt = self.alternatives_for(capability_id, expected_evidence, exclude=attempted_set)
        if cls in {"unavailable", "not_found", "invalid_input", "unknown", "transient"} and alt and budgets.can_alternative():
            return RecoveryDecision(
                "change_strategy",
                f"use alternative capability {alt}",
                cls,
                alternative_capability=alt,
                consume_repair=True,
                consume_alternative=True,
            )
        if cls == "invalid_input" and alt is None:
            return RecoveryDecision("clarify", "request lacks valid input; ask the user", cls)
        if budgets.can_repair() and retry_class != "none" and cls in {"transient", "unknown"}:
            return RecoveryDecision("retry_same", "bounded retry", cls, consume_repair=True)
        return RecoveryDecision("stop_no_progress", f"no safe recovery remains ({cls})", cls)


@dataclass
class RepairPlan:
    plan: PlanResult
    repaired_step_id: str = ""
    new_capability_id: str = ""
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "repaired_step_id": self.repaired_step_id,
            "new_capability_id": self.new_capability_id,
            "note": self.note,
            "step_count": len(self.plan.steps),
        }


def repair_failed_dependency(
    plan: PlanResult,
    *,
    failed_step_id: str,
    registry: CapabilityRegistry,
    recovery: RecoveryManager,
    budgets: Optional[BudgetState] = None,
    attempted: Iterable[str] = (),
) -> RepairPlan:
    """Replace only the failed step with an alternative producer; keep verified work intact."""
    budgets = budgets or BudgetState()
    step = next((s for s in plan.steps if s.step_id == failed_step_id), None)
    if step is None:
        return RepairPlan(plan=plan, note="failed step not found")
    rec = registry.get(step.capability_id)
    expected = list(step.expected_evidence) or (list(rec.spec.produces) if rec else [])
    alt = recovery.alternatives_for(step.capability_id, expected, exclude=attempted)
    if not alt or not budgets.can_alternative():
        return RepairPlan(plan=plan, note="no alternative capability within budget")
    alt_rec = registry.get(alt)
    if alt_rec is None or alt_rec.unsupported_reason:
        return RepairPlan(plan=plan, note="alternative capability is unverified or unavailable")
    new_step = step.model_copy(
        update={
            "capability_id": alt,
            "capability_version": alt_rec.spec.version,
            "expected_evidence": [ev for ev in (*alt_rec.spec.produces, *alt_rec.spec.observes)][:8] or expected,
        }
    )
    new_steps = [new_step if s.step_id == failed_step_id else s for s in plan.steps]
    budgets.consume_alternative()
    budgets.consume_repair()
    new_plan = plan.model_copy(update={"steps": new_steps, "plan_id": plan.plan_id + "-r"})
    return RepairPlan(
        plan=new_plan,
        repaired_step_id=failed_step_id,
        new_capability_id=alt,
        note=f"replaced {step.capability_id} with {alt} for {', '.join(expected) or 'expected evidence'}",
    )

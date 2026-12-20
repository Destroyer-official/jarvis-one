"""
Minimal scenario harness for goal verification.

A scenario is a frozen recording: the owner's turns, the capabilities that were
allowed, the evidence an observer produced, and the verdict trusted code must
reach. It runs with no models, no network and no clock dependency, so it is
safe in CI and can be replayed against any future router.

The point is to make the *incidents* permanent. Each ``incident`` field names
the original regression so a future refactor that reintroduces it fails here
before it reaches a channel.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from jarvis_one.platform.contracts import (
    Evidence,
    GoalResult,
    GoalSpec,
    GoalStatus,
    RunAggregate,
    RunState,
)
from jarvis_one.platform.verification import (
    DEFAULT_REGISTRY,
    VerifierRegistry,
    VerifyContext,
)

#: Fixed clock so freshness assertions are deterministic.
NOW = "2026-12-20T10:00:00+00:00"


@dataclass(frozen=True)
class Scenario:
    """One recorded owner interaction and its required verdict."""

    name: str
    incident: str
    turns: tuple[str, ...]
    goals: tuple[GoalSpec, ...]
    evidence: tuple[Evidence, ...]
    expect_goals: dict[str, GoalStatus]
    expect_run: RunState
    allowed_capabilities: tuple[str, ...] = ()
    forbidden_effects: tuple[str, ...] = ()
    expect_facts_contain: tuple[str, ...] = ()
    notes: str = ""

    def forbidden_violations(self) -> list[str]:
        """Capabilities that were declared forbidden but appear in the plan."""
        used = {goal.action for goal in self.goals}
        return sorted(used & set(self.forbidden_effects))

    def disallowed_capabilities(self) -> list[str]:
        """Goals whose action was not in the allowed set (empty set = allow all)."""
        if not self.allowed_capabilities:
            return []
        allowed = set(self.allowed_capabilities)
        return sorted({goal.action for goal in self.goals} - allowed)


@dataclass
class ScenarioOutcome:
    scenario: Scenario
    results: list[GoalResult] = field(default_factory=list)
    aggregate: RunAggregate | None = None

    @property
    def statuses(self) -> dict[str, GoalStatus]:
        return {result.goal_id: result.status for result in self.results}

    @property
    def reasons(self) -> dict[str, str]:
        return {result.goal_id: result.reason for result in self.results}

    def mismatches(self) -> list[str]:
        problems: list[str] = []
        for goal_id, expected in self.scenario.expect_goals.items():
            actual = self.statuses.get(goal_id)
            actual_label = actual.value if actual is not None else "missing"
            if actual is not expected:
                problems.append(
                    f"{goal_id}: expected {expected.value}, got {actual_label} "
                    f"({self.reasons.get(goal_id, '')})"
                )
        if self.aggregate is not None and self.aggregate.status is not self.scenario.expect_run:
            problems.append(
                f"run: expected {self.scenario.expect_run.value}, "
                f"got {self.aggregate.status.value} ({self.aggregate.explanation})"
            )
        for needle in self.scenario.expect_facts_contain:
            facts = self.aggregate.verified_facts() if self.aggregate else []
            if not any(needle in fact for fact in facts):
                problems.append(f"facts: missing {needle!r} in {facts}")
        return problems


def run_scenario(
    scenario: Scenario,
    *,
    registry: VerifierRegistry | None = None,
    now: str = NOW,
) -> ScenarioOutcome:
    """Verify a scenario and aggregate it exactly as the runner would."""
    active = registry or DEFAULT_REGISTRY
    context = VerifyContext(now=now)

    results = active.verify_all(scenario.goals, scenario.evidence, context)
    aggregate = active.aggregate(
        run_id=f"run-{scenario.name}",
        goals=scenario.goals,
        results=results,
    )
    return ScenarioOutcome(scenario=scenario, results=results, aggregate=aggregate)


def evidence(
    capability: str,
    kind: str,
    value: Any = None,
    *,
    units: str = "",
    provenance: str = "",
    observer: str = "observer",
    target: Any = None,
    observed_at: str = NOW,
    rejected_reason: str = "",
) -> Evidence:
    """Terse constructor used by the case table."""
    return Evidence(
        capability=capability,
        kind=kind,
        value=value,
        units=units,
        provenance=provenance,
        observer=observer,
        target=target,
        observed_at=observed_at,
        rejected_reason=rejected_reason,
    )


def goal(
    goal_id: str,
    action: str,
    *,
    intent: str = "measure",
    target: Any = None,
    required_evidence: Sequence[str] = ("completed_measurement",),
    constraints: dict[str, Any] | None = None,
    required: bool = True,
    depends_on: Sequence[str] = (),
    unresolved: Sequence[str] = (),
) -> GoalSpec:
    """Terse goal constructor used by the case table."""
    return GoalSpec(
        goal_id=goal_id,
        intent=intent,
        action=action,
        target=target,
        required_evidence=tuple(required_evidence),
        constraints=dict(constraints or {}),
        required=required,
        depends_on=tuple(depends_on),
        unresolved_references=tuple(unresolved),
    )

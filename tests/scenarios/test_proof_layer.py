"""Regression tests for the goal-verification layer (L9-01, L9-02)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from jarvis_one.platform.contracts import (
    Approval,
    Delivery,
    DeliveryState,
    EffectClass,
    Evidence,
    GoalSpec,
    GoalStatus,
    Request,
    RunState,
    Target,
    can_transition,
    canonical_digest,
    capability_from_tool_spec,
    run_state_from_worklist,
    snapshot_from_worklist,
)
from jarvis_one.platform.verification import (
    DEFAULT_REGISTRY,
    EvidenceKind,
    VerifierRegistry,
    VerifyContext,
)

from .cases import ALL_SCENARIOS, FASTCOM
from .harness import NOW, run_scenario

# --------------------------------------------------------------------------- #
# recorded incidents
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("scenario", ALL_SCENARIOS, ids=lambda s: s.name)
def test_recorded_scenario_reaches_required_verdict(scenario):
    outcome = run_scenario(scenario)
    assert outcome.mismatches() == []
    assert scenario.forbidden_violations() == []
    assert scenario.disallowed_capabilities() == []


@pytest.mark.parametrize("scenario", ALL_SCENARIOS, ids=lambda s: s.name)
def test_no_scenario_reports_success_without_evidence(scenario):
    """A completed run must carry verified facts for every required goal."""
    outcome = run_scenario(scenario)
    if outcome.aggregate is None or outcome.aggregate.status is not RunState.COMPLETED:
        return
    verified = [r for r in outcome.results if r.status is GoalStatus.VERIFIED]
    assert verified, f"{scenario.name} completed with no verified goal"
    for result in verified:
        assert result.evidence_ids, f"{scenario.name}:{result.goal_id} has no evidence"


def test_negative_cases_outnumber_positive_cases():
    """The suite must stay adversarial, not a pile of happy paths."""
    positives = [s for s in ALL_SCENARIOS if s.expect_run is RunState.COMPLETED]
    assert len(ALL_SCENARIOS) - len(positives) > len(positives)


# --------------------------------------------------------------------------- #
# verifier registry behaviour
# --------------------------------------------------------------------------- #


def test_unknown_capability_fails_closed():
    registry = VerifierRegistry()
    goal = GoalSpec(
        goal_id="g1",
        intent="mutate",
        action="mystery.tool",
        required_evidence=("anything",),
    )
    result = registry.verify(goal, [])
    assert result.status is GoalStatus.BLOCKED
    assert result.reason.startswith("no_verifier:")


def test_verifier_exception_never_passes():
    registry = VerifierRegistry()

    def explode(goal, evidence, ctx):
        raise RuntimeError("boom")

    registry.register("boom.tool", explode)
    goal = GoalSpec(
        goal_id="g1", intent="mutate", action="boom.tool", required_evidence=("anything",)
    )
    result = registry.verify(goal, [])
    assert result.status is GoalStatus.FAILED
    assert "verifier_error" in result.reason


def test_rejected_evidence_is_ignored():
    registry = DEFAULT_REGISTRY
    goal = GoalSpec(
        goal_id="g-speed",
        intent="measure",
        action="speed.test_download",
        target=FASTCOM,
        required_evidence=("completed_measurement",),
    )
    stale = Evidence(
        capability="speed.test_download",
        kind=EvidenceKind.COMPLETED_MEASUREMENT.value,
        value=12.0,
        units="Mbps",
        provenance="fast.com",
        target=FASTCOM,
        observed_at=NOW,
        rejected_reason="partial_sample",
    )
    result = registry.verify(goal, [stale], VerifyContext(now=NOW))
    assert result.status is GoalStatus.FAILED


def test_evidence_for_other_capability_is_not_borrowed():
    registry = DEFAULT_REGISTRY
    goal = GoalSpec(
        goal_id="g-speed",
        intent="measure",
        action="speed.test_download",
        target=FASTCOM,
        required_evidence=("completed_measurement",),
    )
    foreign = Evidence(
        capability="system.kill_process",
        kind=EvidenceKind.COMPLETED_MEASUREMENT.value,
        value=99.0,
        units="Mbps",
        provenance="fast.com",
        target=FASTCOM,
        observed_at=NOW,
    )
    result = registry.verify(goal, [foreign], VerifyContext(now=NOW))
    assert result.status is GoalStatus.FAILED


def test_aggregate_requires_every_required_goal():
    goals = (
        GoalSpec("a", "measure", "speed.test_download", target=FASTCOM,
                 required_evidence=("completed_measurement",)),
        GoalSpec("b", "measure", "speed.test_download", target=FASTCOM,
                 required_evidence=("completed_measurement",), required=False),
    )
    good = Evidence(
        capability="speed.test_download",
        kind=EvidenceKind.COMPLETED_MEASUREMENT.value,
        value=50.0,
        units="Mbps",
        provenance="fast.com",
        target=FASTCOM,
        observed_at=NOW,
    )
    results = DEFAULT_REGISTRY.verify_all(goals, [good], VerifyContext(now=NOW))
    aggregate = DEFAULT_REGISTRY.aggregate("run-1", goals, results)
    assert aggregate.status is RunState.COMPLETED


def test_cancellation_overrides_partial_verification():
    goals = (GoalSpec("a", "measure", "speed.test_download", target=FASTCOM,
                      required_evidence=("completed_measurement",)),)
    results = DEFAULT_REGISTRY.verify_all(goals, [], VerifyContext(now=NOW))
    aggregate = DEFAULT_REGISTRY.aggregate("run-1", goals, results, cancelled=True)
    assert aggregate.status is RunState.CANCELLED
    assert aggregate.is_success is False


# --------------------------------------------------------------------------- #
# contracts: transitions
# --------------------------------------------------------------------------- #


def test_run_transitions_reject_terminal_reentry():
    assert can_transition(RunState.RECEIVED, RunState.PLANNING)
    assert can_transition(RunState.EXECUTING, RunState.VERIFYING)
    assert not can_transition(RunState.COMPLETED, RunState.EXECUTING)
    assert not can_transition(RunState.FAILED, RunState.VERIFYING)
    assert not can_transition("nonsense", RunState.PLANNING)


def test_legacy_completed_is_not_trusted():
    run = SimpleNamespace(run_id="r1", session_id="s1", goal="x", status="completed")
    assert run_state_from_worklist(run) is RunState.COMPLETED
    # ...but the projection marks it for re-verification, not as a verdict.
    snapshot = snapshot_from_worklist(run)
    assert snapshot["legacy_status"] == "completed"
    assert "verdict" not in snapshot


def test_snapshot_projects_legacy_steps():
    run = SimpleNamespace(
        run_id="r1",
        session_id="s1",
        goal="close chrome",
        status="running",
        created_at=1.0,
        sent_at="t0",
        replied_at="",
        errors=["boom"],
        degraded_reason=None,
        steps=[
            SimpleNamespace(
                id=1,
                title="close",
                tool="system.close_app",
                arguments={"app": "chrome"},
                status="awaiting_approval",
                error=None,
                duration_ms=12.0,
                repair_attempted=False,
            )
        ],
    )
    snapshot = snapshot_from_worklist(run)
    assert snapshot["state"] == RunState.EXECUTING.value
    assert snapshot["steps"][0]["state"] == "waiting_for_approval"
    assert snapshot["steps"][0]["legacy_status"] == "awaiting_approval"


# --------------------------------------------------------------------------- #
# contracts: approval binding
# --------------------------------------------------------------------------- #


def test_approval_is_invalidated_by_a_changed_target():
    goal = GoalSpec("g1", "mutate", "system.close_app", target=FASTCOM,
                    required_evidence=("target_gone",))
    approval = Approval.issue(
        principal="owner", channel="console", run_id="r1", goal=goal, arguments={"a": 1}
    )
    assert approval.matches(goal, {"a": 1}, principal="owner")

    other = GoalSpec("g1", "mutate", "system.close_app",
                     target=Target(kind="web", stable_id="https://elsewhere.example"),
                     required_evidence=("target_gone",))
    assert not approval.matches(other, {"a": 1}, principal="owner")


def test_approval_is_invalidated_by_changed_arguments():
    goal = GoalSpec("g1", "mutate", "file.write", target=FASTCOM,
                    required_evidence=("file_exists",))
    approval = Approval.issue(
        principal="owner", channel="console", run_id="r1", goal=goal, arguments={"path": "a"}
    )
    assert not approval.matches(goal, {"path": "b"}, principal="owner")


def test_approval_is_single_use_and_principal_scoped():
    goal = GoalSpec("g1", "mutate", "file.write", target=FASTCOM,
                    required_evidence=("file_exists",))
    approval = Approval.issue(
        principal="owner", channel="console", run_id="r1", goal=goal, arguments={"path": "a"}
    )
    assert not approval.matches(goal, {"path": "a"}, principal="someone_else")
    consumed = approval.consume()
    assert consumed.consumed_at
    assert not consumed.matches(goal, {"path": "a"}, principal="owner")


def test_expired_approval_is_refused():
    goal = GoalSpec("g1", "mutate", "file.write", target=FASTCOM,
                    required_evidence=("file_exists",))
    approval = Approval.issue(
        principal="owner", channel="console", run_id="r1", goal=goal,
        arguments={"path": "a"}, ttl_seconds=1,
    )
    assert not approval.matches(
        goal, {"path": "a"}, principal="owner", reference="2099-01-01T00:00:00+00:00"
    )


# --------------------------------------------------------------------------- #
# contracts: delivery truth
# --------------------------------------------------------------------------- #


def test_timeout_is_unknown_not_failed():
    delivery = Delivery(recipient="+1555", channel="whatsapp", dedupe_key="k")
    delivery.mark_accepted("wamid.1")
    delivery.mark_unknown("read_timeout")
    assert delivery.state is DeliveryState.UNKNOWN
    assert delivery.resend_allowed is False


def test_only_failed_delivery_may_be_resent():
    delivery = Delivery(recipient="+1555", channel="whatsapp", dedupe_key="k")
    assert delivery.resend_allowed is False
    delivery.mark_failed("401 unauthorized")
    assert delivery.resend_allowed is True


# --------------------------------------------------------------------------- #
# contracts: identity
# --------------------------------------------------------------------------- #


def test_request_dedupe_key_is_channel_scoped():
    first = Request(
        channel="whatsapp", principal="owner", external_message_id="m1", conversation_id="c1"
    )
    replay = Request(
        channel="whatsapp", principal="owner", external_message_id="m1", conversation_id="c1"
    )
    other_contact = Request(
        channel="whatsapp", principal="guest", external_message_id="m1", conversation_id="c1"
    )
    assert first.dedupe_key() == replay.dedupe_key()
    assert first.dedupe_key() != other_contact.dedupe_key()


def test_target_identity_ignores_resolution_time():
    a = Target(kind="file", stable_id="C:/x.txt", resolved_at="2026-12-20T09:00:00+00:00")
    b = Target(kind="file", stable_id="C:/x.txt", resolved_at="2026-12-20T11:00:00+00:00")
    assert a.same_identity(b)
    assert a.digest() == b.digest()
    assert not a.same_identity(Target(kind="file", stable_id="C:/y.txt"))


def test_target_freshness_window():
    target = Target(kind="file", stable_id="C:/x.txt", resolved_at=NOW)
    assert target.is_fresh(60, reference="2026-12-20T10:00:30+00:00")
    assert not target.is_fresh(60, reference="2026-12-20T10:05:00+00:00")


def test_capability_projection_from_tool_spec():
    spec = SimpleNamespace(
        name="system.close_app",
        description="close an app",
        parameters={"type": "object"},
        safety="dangerous",
    )
    capability = capability_from_tool_spec(spec, verifier="window_closed")
    assert capability.effect_class is EffectClass.IRREVERSIBLE_WRITE
    assert capability.mutating is True
    assert capability.verifier == "window_closed"


def test_digest_is_order_independent():
    assert canonical_digest({"a": 1, "b": 2}) == canonical_digest({"b": 2, "a": 1})
    assert canonical_digest({"a": 1}) != canonical_digest({"a": 2})

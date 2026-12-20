"""Tests proving dynamic capability discovery, planning, evidence evaluation, and shadow safety (D02–D10, D13)."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from jarvis_one.platform.dynamic import (
    BackwardPlanner,
    CapabilityRegistry,
    CapabilitySpec,
    EffectClass,
    EntityRef,
    EvidenceEvaluator,
    EvidenceLedger,
    EvidenceType,
    GoalMode,
    GoalSpec,
    IntentDecision,
    ObservationRecorder,
    OutcomeState,
    RunContext,
    SemanticIntentExtractor,
    default_registry,
)
from jarvis_one.platform.goal_shadow import compare_run


def test_window_absent_plans_list_then_close_not_list_only():
    reg = default_registry()
    planner = BackwardPlanner(reg)
    goal = GoalSpec(
        goal_id="g-close",
        source_text="Close Notepad",
        mode=GoalMode.ACT,
        subject_class="application_window",
        subject=EntityRef(kind="application_window", display_name="Notepad", source="user"),
        desired_relation="window_state",
        desired_value="closed",
        required_evidence=[EvidenceType.WINDOW_ABSENT],
    )
    bp = planner.plan([goal])
    assert [s.capability_id for s in bp.steps] == ["automation.list_windows", "system.close_app"]
    assert bp.gaps == []


def test_unseen_capability_registered_at_runtime_is_discovered_without_planner_changes():
    reg = CapabilityRegistry()
    spec = CapabilitySpec(
        version="1.0.0",
        description="Calibrate an attached thermal probe and return verified calibration reading.",
        produces=["sensor_calibrated"],
        effect_class=EffectClass.CONTROL,
        permission_scope=["hardware.calibrate"],
        verification_adapter="generic",
        cost_estimate=1.0,
        subject_kinds=["sensor"],
        entity_argument="probe_id",
    )
    reg.sync_from_catalog(
        [
            {
                "name": "lab.calibrate_sensor",
                "description": spec.description,
                "safety": "caution",
                "category": "hardware",
            }
        ],
        tool_specs={"lab.calibrate_sensor": SimpleNamespace(capability=spec)},
    )
    planner = BackwardPlanner(reg)
    goal = GoalSpec(
        goal_id="g-cal",
        source_text="Calibrate thermal probe P7",
        mode=GoalMode.ACT,
        subject_class="sensor",
        subject=EntityRef(kind="sensor", display_name="P7", source="user"),
        required_evidence=["sensor_calibrated"],
    )
    bp = planner.plan([goal])
    assert [s.capability_id for s in bp.steps] == ["lab.calibrate_sensor"]
    assert bp.steps[0].argument_bindings == {"probe_id": "P7"}
    assert bp.gaps == []


def test_semantic_intent_target_and_mood_substitution():
    reg = default_registry()
    ext = SemanticIntentExtractor()
    planner = BackwardPlanner(reg)

    # Target substitution with completely unseen app names
    for app in ("ZyloxPad", "QuantaNote", "HeliosDeck"):
        res = ext.extract(f"Uninstall {app}", registry=reg)
        assert res.decision is IntentDecision.CHANGE
        assert res.goals[0].subject.display_name == app
        bp = planner.plan(res.goals)
        assert [s.capability_id for s in bp.steps] == ["system.apps_installed", "system.package_uninstall"]

    # Synonym removal
    rem = ext.extract("Remove Example Browser", registry=reg)
    assert rem.decision is IntentDecision.CHANGE
    assert [s.capability_id for s in planner.plan(rem.goals).steps] == ["system.apps_installed", "system.package_uninstall"]

    # Collection query does not ask "which app?"
    lst = ext.extract("List installed applications", registry=reg)
    assert lst.decision is IntentDecision.INFORMATION
    assert lst.clarification_needed is False
    assert [s.capability_id for s in planner.plan(lst.goals).steps] == ["system.apps_installed"]

    # Negation & how-to mood NEVER propose mutations
    for non_mut in (
        "How would I remove ZyloxPad?",
        "Do not uninstall ZyloxPad",
        "Prevent removing Example Browser",
    ):
        r = ext.extract(non_mut, registry=reg)
        assert r.decision is IntentDecision.INFORMATION
        assert r.goals[0].mode is GoalMode.EXPLAIN
        assert planner.plan(r.goals).steps == []

    # Social greeting stays conversational
    hi = ext.extract("hello bro", registry=reg)
    assert hi.decision is IntentDecision.SOCIAL
    assert hi.goals[0].mode is GoalMode.CONVERSATION


def test_evidence_evaluator_distinguishes_all_package_removal_outcomes():
    reg = default_registry()
    recorder = ObservationRecorder(reg)
    evaluator = EvidenceEvaluator(reg)
    goal = GoalSpec(
        goal_id="g-rem",
        source_text="Uninstall ZyloxPad",
        mode=GoalMode.ACT,
        subject_class="software_package",
        subject=EntityRef(kind="software_package", display_name="ZyloxPad", source="user"),
        desired_relation="installation_state",
        desired_value="absent",
        required_evidence=[EvidenceType.SOFTWARE_REMOVAL_VERIFIED],
    )

    cases = [
        (
            {
                "ok": True,
                "status": "removed",
                "removed": True,
                "changed": True,
                "package": {"id": "winget:Acme.ZyloxPad", "name": "ZyloxPad"},
                "verification": {"status": "removed", "absent_in": ["registry", "winget"], "present_in": []},
            },
            OutcomeState.VERIFIED,
            "removed",
        ),
        (
            {
                "ok": True,
                "status": "already_absent",
                "removed": False,
                "changed": False,
                "package": {"name": "ZyloxPad"},
                "verification": {"status": "already_absent", "absent_in": ["registry", "winget"]},
            },
            OutcomeState.ALREADY_SATISFIED,
            "already_absent",
        ),
        (
            {
                "ok": True,
                "status": "pending_restart",
                "removed": False,
                "pending_restart": True,
                "package": {"name": "ZyloxPad"},
                "verification": {"status": "pending_restart", "absent_in": [], "present_in": []},
            },
            OutcomeState.WAITING,
            "pending_restart",
        ),
        (
            {
                "ok": False,
                "status": "inconsistent_inventory",
                "removed": False,
                "package": {"name": "ZyloxPad"},
                "verification": {"status": "inconsistent_inventory", "absent_in": ["winget"], "present_in": ["registry"]},
            },
            OutcomeState.UNKNOWN,
            "inconsistent_inventory",
        ),
        (
            {
                "ok": False,
                "status": "still_installed",
                "removed": False,
                "package": {"name": "ZyloxPad"},
                "verification": {"status": "still_installed", "absent_in": [], "present_in": ["registry"]},
            },
            OutcomeState.FAILED,
            "still_installed",
        ),
        (
            {
                "ok": False,
                "status": "cancelled",
                "removed": False,
                "reason": "installer_cancelled_1602",
                "package": {"name": "ZyloxPad"},
            },
            OutcomeState.CANCELLED,
            "installer_cancelled_1602",
        ),
        (
            {
                "ok": False,
                "status": "blocked",
                "removed": False,
                "reason": "target_identity_changed",
                "package": {"name": "ZyloxPad"},
            },
            OutcomeState.BLOCKED,
            "target_identity_changed",
        ),
    ]

    for payload, expected_state, expected_reason in cases:
        ledger = EvidenceLedger()
        obs = recorder.record_tool_step(
            run_id="r-test",
            tool_name="system.package_uninstall",
            arguments={"query": "ZyloxPad"},
            result=payload,
            step_id=1,
        )
        assert obs
        for item in obs:
            ledger.add(item)
        run_eval = evaluator.evaluate([goal], ledger)
        outcome = run_eval.outcomes[0]
        assert outcome.state is expected_state, f"payload={payload['status']} got={outcome.state}"
        assert outcome.reason_code == expected_reason


def test_goal_shadow_catches_false_package_uninstall():
    now = datetime.now(timezone.utc).isoformat()
    run = SimpleNamespace(
        run_id="r-false-uninstall",
        session_id="s1",
        goal="uninstall ZyloxPad",
        status="completed",
        steps=[
            SimpleNamespace(
                id=1,
                tool="system.package_uninstall",
                status="done",
                arguments={"query": "ZyloxPad"},
                result={
                    "ok": True,
                    "removed": False,
                    "status": "still_installed",
                    "package": {"id": "winget:Acme.ZyloxPad", "name": "ZyloxPad"},
                    "verification": {"status": "still_installed", "absent_in": [], "present_in": ["registry"]},
                },
            )
        ],
    )
    cmp = compare_run(run, now=now)
    assert cmp.kind == "disagreement_false_success"
    assert cmp.shadow_success is False


def test_run_contexts_are_independent():
    a = RunContext(run_id="r1", principal_id="alice", session_id="s-alice", channel="console")
    b = RunContext(run_id="r2", principal_id="bob", session_id="s-bob", channel="whatsapp")
    assert a.run_id != b.run_id
    assert a.principal_id != b.principal_id
    assert a.session_id != b.session_id


def test_real_whatsapp_replay_regressions_fixed():
    """Guards real regressions replayed from data/logs/whatsapp_history.jsonl."""
    reg = default_registry()
    ext = SemanticIntentExtractor()
    planner = BackwardPlanner(reg)

    # Typo greeting must never hash-collide into whatsapp.send.
    helo = ext.extract("helo", registry=reg)
    assert helo.decision is IntentDecision.SOCIAL
    assert helo.goals[0].mode is GoalMode.CONVERSATION

    # Closing a running browser must plan list_windows -> close_app (not listing alone).
    close_chrome = ext.extract("can you close running chrome browser", registry=reg)
    assert close_chrome.decision is IntentDecision.CHANGE
    assert close_chrome.clarification_needed is False
    assert [s.capability_id for s in planner.plan(close_chrome.goals).steps] == [
        "automation.list_windows",
        "system.close_app",
    ]

    # Typo/filler installation query must pick apps_installed, not apps_running.
    brave_check = ext.extract("is brave in installed my sys", registry=reg)
    assert brave_check.decision is IntentDecision.INFORMATION
    assert brave_check.goals[0].mode is GoalMode.OBSERVE
    assert [s.capability_id for s in planner.plan(brave_check.goals).steps] == ["system.apps_installed"]

    # Uninstall request must plan apps_installed -> package_uninstall (never processes).
    uninstall = ext.extract("uninstall brave", registry=reg)
    assert uninstall.decision is IntentDecision.CHANGE
    assert [s.capability_id for s in planner.plan(uninstall.goals).steps] == [
        "system.apps_installed",
        "system.package_uninstall",
    ]

    # Power command resolves cleanly to system.power without asking "which app?".
    shutdown = ext.extract("shutdown my pc", registry=reg)
    assert shutdown.decision is IntentDecision.CHANGE
    assert shutdown.clarification_needed is False
    assert shutdown.candidates[0]["name"] == "system.power"

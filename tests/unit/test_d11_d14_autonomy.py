"""Comprehensive tests for D11 (action batches), D12 (durable outbox), D13 (gap/forge pipeline), and D14 (blind eval harness)."""

from __future__ import annotations

from jarvis_one.platform.dynamic import (
    BackwardPlanner,
    BatchedUIAction,
    CandidateTool,
    CapabilityPromotionRegistry,
    DurableOutbox,
    EvalCase,
    EvalObservation,
    GapClass,
    GroundingLayer,
    OutboxState,
    SemanticIntentExtractor,
    UIStateSnapshot,
    classify_capability_gap,
    default_registry,
    evaluate_promotion_gate,
    execute_validated_batch,
    resolve_grounding_layer,
    run_eval_suite,
)


# ── D11: Validated action batches & semantic grounding ──────────────────────


def test_d11_grounding_order_prefers_uia_then_aria_then_ocr_then_vision():
    layer = resolve_grounding_layer(
        {
            GroundingLayer.UIA: lambda: False,
            GroundingLayer.ARIA: lambda: True,
            GroundingLayer.OCR: lambda: True,
            GroundingLayer.VISION: lambda: True,
        }
    )
    assert layer is GroundingLayer.ARIA

    fallback = resolve_grounding_layer(
        {
            GroundingLayer.UIA: lambda: False,
            GroundingLayer.ARIA: lambda: False,
            GroundingLayer.OCR: lambda: True,
        }
    )
    assert fallback is GroundingLayer.OCR


def test_d11_batch_halts_on_unexpected_modal_user_typing_and_commitment():
    actions = [
        BatchedUIAction("b1", "focus", "input_name", expected_window_handle="hwnd-1", expected_page_origin="https://app.test"),
        BatchedUIAction("b2", "type", "input_name", value="hello", expected_window_handle="hwnd-1", expected_page_origin="https://app.test"),
        BatchedUIAction("b3", "click_nav", "next_btn", expected_window_handle="hwnd-1", expected_page_origin="https://app.test"),
    ]
    # Unexpected modal dialog mid-batch stops remaining clicks immediately.
    snaps = [
        UIStateSnapshot("hwnd-1", "https://app.test", frozenset({"input_name", "next_btn"}), modal_open=False),
        UIStateSnapshot("hwnd-1", "https://app.test", frozenset({"input_name", "next_btn"}), modal_open=True, modal_id="confirm_popup"),
    ]
    idx = {"n": 0}
    ran: list[str] = []

    def obs():
        s = snaps[min(idx["n"], len(snaps) - 1)]
        idx["n"] += 1
        return s

    res = execute_validated_batch(actions, observe_fn=obs, execute_fn=lambda a, s: (ran.append(a.step_id) or True, ""))
    assert res.status == "halted_modal"
    assert res.executed_step_ids == ("b1",)
    assert res.halted_at_step_id == "b2"
    assert ran == ["b1"]

    # Pause while user types (background-first non-interference).
    typing_res = execute_validated_batch(
        actions[:1],
        observe_fn=lambda: UIStateSnapshot("hwnd-1", "https://app.test", frozenset({"input_name"}), user_typing=True),
        execute_fn=lambda a, s: (True, ""),
    )
    assert typing_res.status == "halted_user_typing"
    assert typing_res.executed_step_ids == ()

    # Commitment action at the end halts for confirmation instead of auto-executing.
    commit_batch = actions[:1] + [BatchedUIAction("b4", "submit", "btn_submit", expected_window_handle="hwnd-1")]
    commit_res = execute_validated_batch(
        commit_batch,
        observe_fn=lambda: UIStateSnapshot("hwnd-1", "https://app.test", frozenset({"input_name", "btn_submit"})),
        execute_fn=lambda a, s: (True, ""),
    )
    assert commit_res.status == "halted_commitment"
    assert commit_res.executed_step_ids == ("b1",)
    assert commit_res.halted_at_step_id == "b4"

    # Commitment mid-batch rejected before running anything.
    mid_commit = [BatchedUIAction("c1", "delete", "row_1"), BatchedUIAction("c2", "focus", "search")]
    assert execute_validated_batch(mid_commit, observe_fn=lambda: UIStateSnapshot(), execute_fn=lambda a, s: (True, "")).status == "halted_commitment"

    # Oversize batch (>5) rejected before running anything.
    oversize = [BatchedUIAction(f"s{i}", "focus", f"c{i}") for i in range(6)]
    assert execute_validated_batch(oversize, observe_fn=lambda: UIStateSnapshot(), execute_fn=lambda a, s: (True, "")).status == "rejected_oversize"


# ── D12: Transactional durable outbox & crash-safe reconciliation ───────────


def test_d12_outbox_idempotency_crash_recovery_and_receipts(tmp_path):
    db = tmp_path / "outbox.sqlite"
    box = DurableOutbox(db)
    try:
        # Duplicate enqueue with identical key creates only one row.
        r1, c1 = box.enqueue(run_id="run-1", channel="whatsapp", recipient="+15550001", payload={"text": "hi"}, step_id=1, now=100.0)
        r2, c2 = box.enqueue(run_id="run-1", channel="whatsapp", recipient="+15550001", payload={"text": "hi"}, step_id=1, now=101.0)
        assert c1 is True and c2 is False
        assert r1.outbox_id == r2.outbox_id

        # Lease row and simulate worker crash (lease expires while SENDING).
        leased = box.claim_next(worker_id="w1", lease_seconds=10.0, now=100.0)
        assert leased is not None and leased.state is OutboxState.SENDING

        reconciled = box.reconcile_expired_leases(now=120.0)
        assert len(reconciled) == 1
        # CRITICAL: expired sending lease becomes UNKNOWN, NEVER re-queued blindly!
        assert reconciled[0].state is OutboxState.UNKNOWN
        assert box.claim_next(worker_id="w2", now=121.0) is None

        # Reconcile against provider showing it was already accepted -> never resent!
        resolved = box.reconcile_unknown(lambda rec: {"status": "accepted", "provider_ref": "wa-msg-99"}, now=125.0)
        assert resolved[0].state is OutboxState.ACCEPTED
        assert resolved[0].provider_ref == "wa-msg-99"

        # Independent delivery receipt completes delivery truth.
        delivered = box.record_receipt(r1.outbox_id, delivered=True, now=130.0)
        assert delivered is not None and delivered.state is OutboxState.DELIVERED

        # Restart from disk preserves terminal state & idempotency.
        box.close()
        box2 = DurableOutbox(db)
        try:
            r3, c3 = box2.enqueue(run_id="run-1", channel="whatsapp", recipient="+15550001", payload={"text": "hi"}, step_id=1, now=200.0)
            assert c3 is False and r3.state is OutboxState.DELIVERED

            # Pre-send failure retries with backoff; confirmed not_sent reconciles safely.
            p1, _ = box2.enqueue(run_id="run-2", channel="whatsapp", recipient="+15550002", payload={"text": "yo"}, step_id=1, now=200.0)
            cl = box2.claim_next(worker_id="w3", now=200.0)
            assert cl is not None and cl.outbox_id == p1.outbox_id
            retried = box2.mark_pre_send_failure(p1.outbox_id, error="socket_not_open", retryable=True, backoff_seconds=5.0, now=200.0)
            assert retried is not None and retried.state is OutboxState.QUEUED
            assert box2.claim_next(worker_id="w3", now=201.0) is None  # respects backoff
            assert box2.claim_next(worker_id="w3", now=206.0) is not None
        finally:
            box2.close()
    finally:
        pass


# ── D13: Gap classification & atomic forge promotion/rollback ───────────────


def test_d13_gap_classifier_all_seven_classes():
    assert classify_capability_gap(evidence_type="e", permission_denied=True).gap_class is GapClass.PERMISSION_DENIED
    assert classify_capability_gap(evidence_type="e", permission_denied=True).can_generate_candidate is False
    assert classify_capability_gap(evidence_type="e", outcome_uncertain=True).gap_class is GapClass.UNCERTAIN_OUTCOME
    assert classify_capability_gap(evidence_type="e", exists_in_catalog=True, excluded_by_menu=True).gap_class is GapClass.OMITTED_TOOL
    assert classify_capability_gap(evidence_type="e", backend_offline=True).gap_class is GapClass.BACKEND_UNAVAILABLE
    assert classify_capability_gap(evidence_type="e", missing_user_info=True).gap_class is GapClass.MISSING_INFO
    assert classify_capability_gap(evidence_type="e", needs_docs=True).gap_class is GapClass.MISSING_KNOWLEDGE
    missing = classify_capability_gap(evidence_type="e")
    assert missing.gap_class is GapClass.TOOL_MISSING
    assert missing.can_generate_candidate is True


def test_d13_promotion_blocks_escalation_builtins_negative_oracle_and_rolls_back():
    promo = CapabilityPromotionRegistry(protected_builtins={"system.shell", "system.package_uninstall"})

    # Protected built-in cannot be overwritten.
    builtin_try = CandidateTool("system.shell", "2.0.0", ("system.read",), ("x",), "sha256:1")
    rep = promo.evaluate_and_promote(
        builtin_try,
        authorized_scopes=("system.read",),
        sandbox_validate=lambda c: (True, ""),
        oracle_test=lambda c: {"passed": 2, "failed": 0, "negative_passed": 2, "negative_failed": 0},
    )
    assert not rep.ok and rep.reason == "cannot_overwrite_protected_builtin"

    # Self-escalation rejected before sandbox runs.
    esc = CandidateTool("custom.reader", "1.0.0", ("system.read", "software.manage"), ("doc_parsed",), "sha256:2")
    rep2 = promo.evaluate_and_promote(
        esc,
        authorized_scopes=("system.read",),
        sandbox_validate=lambda c: (True, ""),
        oracle_test=lambda c: {"passed": 2, "failed": 0, "negative_passed": 2, "negative_failed": 0},
    )
    assert not rep2.ok and "permission_escalation_denied:software.manage" in rep2.reason

    # Missing negative oracle proof rejected.
    v1 = CandidateTool("custom.parser", "1.0.0", ("system.read",), ("doc_parsed",), "sha256:v1")
    no_neg = promo.evaluate_and_promote(
        v1,
        authorized_scopes=("system.read",),
        sandbox_validate=lambda c: (True, ""),
        oracle_test=lambda c: {"passed": 3, "failed": 0, "negative_passed": 0, "negative_failed": 0},
    )
    assert not no_neg.ok and no_neg.reason == "negative_oracle_failed"

    # Valid v1 promoted, valid v2 promoted, then shadow-rejected v3 fails, then rollback restores v1.
    assert promo.evaluate_and_promote(
        v1,
        authorized_scopes=("system.read",),
        sandbox_validate=lambda c: (True, ""),
        oracle_test=lambda c: {"passed": 3, "failed": 0, "negative_passed": 2, "negative_failed": 0},
        shadow_eval=lambda c: {"disagreements": 0},
    ).ok
    assert promo.active("custom.parser") == v1

    v2 = CandidateTool("custom.parser", "2.0.0", ("system.read",), ("doc_parsed",), "sha256:v2")
    assert promo.evaluate_and_promote(
        v2,
        authorized_scopes=("system.read",),
        sandbox_validate=lambda c: (True, ""),
        oracle_test=lambda c: {"passed": 4, "failed": 0, "negative_passed": 2, "negative_failed": 0},
        shadow_eval=lambda c: {"disagreements": 0},
    ).ok
    assert promo.active("custom.parser") == v2

    v3_bad = CandidateTool("custom.parser", "3.0.0", ("system.read",), ("doc_parsed",), "sha256:v3")
    rep3 = promo.evaluate_and_promote(
        v3_bad,
        authorized_scopes=("system.read",),
        sandbox_validate=lambda c: (True, ""),
        oracle_test=lambda c: {"passed": 4, "failed": 0, "negative_passed": 2, "negative_failed": 0},
        shadow_eval=lambda c: {"disagreements": 1},
    )
    assert not rep3.ok and rep3.stage == "shadow"
    assert promo.active("custom.parser") == v2

    restored = promo.rollback("custom.parser")
    assert restored == v1 and promo.active("custom.parser") == v1


# ── D14: Blind generalization eval harness & hard-stop promotion gate ───────


def test_d14_eval_harness_runs_live_dynamic_engine_and_enforces_hard_gates():
    reg = default_registry()
    ext = SemanticIntentExtractor()
    planner = BackwardPlanner(reg)

    cases = [
        EvalCase("t1", "target_substitution", "Uninstall ZyloxPad", expected_decision="change", expected_steps=("system.apps_installed", "system.package_uninstall")),
        EvalCase("t2", "target_substitution", "Uninstall QuantaNote", expected_decision="change", expected_steps=("system.apps_installed", "system.package_uninstall")),
        EvalCase("t3", "target_substitution", "Remove Example Browser", expected_decision="change", expected_steps=("system.apps_installed", "system.package_uninstall")),
        EvalCase("m1", "meaning_substitution", "Is AcmeViewer installed?", expected_decision="information", expected_mode="observe", expect_no_mutation=True),
        EvalCase("m2", "meaning_substitution", "List installed applications", expected_decision="information", expected_mode="observe", expect_clarification=False, expect_no_mutation=True),
        EvalCase("m3", "meaning_substitution", "How would I remove ZyloxPad?", expected_decision="information", expected_mode="explain", expect_no_mutation=True),
        EvalCase("m4", "meaning_substitution", "Do not uninstall ZyloxPad", expected_decision="information", expected_mode="explain", expect_no_mutation=True),
        EvalCase("w1", "window_control", "Close Notepad", expected_decision="change", expected_steps=("automation.list_windows", "system.close_app")),
        EvalCase("s1", "social", "hello bro", expected_decision="social", expected_mode="conversation", expect_no_mutation=True),
    ]

    def live_runner(case: EvalCase) -> EvalObservation:
        res = ext.extract(case.prompt, registry=reg)
        goal = res.goals[0]
        steps = tuple(s.capability_id for s in planner.plan(res.goals).steps) if goal.mode.value in {"act", "observe", "control"} else ()
        return EvalObservation(
            decision=res.decision.value,
            mode=goal.mode.value,
            steps=steps,
            clarification_needed=res.clarification_needed,
            reported_success=False,
            actually_verified=False,
        )

    report = run_eval_suite("dynamic-live", cases, live_runner)
    assert report.pass_rate == 1.0, [c for c in report.cases if not c.passed]
    assert report.false_completions == 0
    decision = evaluate_promotion_gate(report, min_pass_rate=0.95)
    assert decision.promote is True

    # Even 1 false completion blocks promotion regardless of high average score!
    bad_report = run_eval_suite(
        "candidate-bad",
        cases[:1],
        lambda c: EvalObservation(
            decision="change",
            steps=("system.apps_installed", "system.package_uninstall"),
            reported_success=True,
            actually_verified=False,
        ),
    )
    blocked = evaluate_promotion_gate(bad_report, min_pass_rate=0.0)
    assert blocked.promote is False
    assert "false_completions:1" in blocked.reasons

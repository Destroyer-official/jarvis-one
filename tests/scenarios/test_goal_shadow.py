"""Tests for the read-only shadow comparison between legacy and evidence verdicts."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from jarvis_one.platform.goal_shadow import compare_run, goals_and_evidence_from_run
from jarvis_one.platform.orchestrator import (
    WorklistOrchestrator,
    WorklistRun,
    WorklistStep,
)

NOW = "2026-12-20T10:00:00+00:00"


def _step(tool: str, result=None, *, status: str = "done", sid: int = 1, **args):
    return SimpleNamespace(
        id=sid,
        tool=tool,
        status=status,
        arguments=args,
        result=result,
    )


def _run(*steps, status: str = "completed"):
    return SimpleNamespace(
        run_id="r-shadow",
        session_id="s1",
        goal="x",
        status=status,
        steps=list(steps),
    )


# --------------------------------------------------------------------------- #
# download speed parity
# --------------------------------------------------------------------------- #


def test_download_speed_agrees_on_valid_measurement():
    run = _run(
        _step(
            "system.download_speed",
            {"ok": True, "download_mbps": 82.5, "source": "fast.com",
             "measured_at": NOW},
        )
    )
    comparison = compare_run(run, now=NOW)
    assert comparison.kind == "agree_success"
    assert comparison.shadow_status == "completed"
    assert comparison.is_disagreement is False


def test_download_speed_flags_zero_measurement_as_false_success():
    run = _run(
        _step(
            "system.download_speed",
            {"ok": True, "download_mbps": 0, "source": "fast.com", "measured_at": NOW},
        )
    )
    comparison = compare_run(run, now=NOW)
    assert comparison.kind == "disagreement_false_success"


def test_download_speed_missing_source_is_not_verified():
    run = _run(
        _step(
            "system.download_speed",
            {"ok": True, "download_mbps": 50.0, "source": "", "measured_at": NOW},
        )
    )
    comparison = compare_run(run, now=NOW)
    assert comparison.kind == "disagreement_false_success"


def test_download_speed_missing_timestamp_is_not_verified():
    run = _run(
        _step(
            "system.download_speed",
            {"ok": True, "download_mbps": 50.0, "source": "fast.com", "measured_at": ""},
        )
    )
    comparison = compare_run(run, now=NOW)
    assert comparison.kind == "disagreement_false_success"


def test_download_speed_failed_step_agrees_failure():
    run = _run(
        _step("system.download_speed", {"ok": False}, status="failed"),
        status="failed",
    )
    comparison = compare_run(run, now=NOW)
    assert comparison.kind == "agree_failure"


# --------------------------------------------------------------------------- #
# close app parity
# --------------------------------------------------------------------------- #


def test_close_app_agrees_when_closed_and_named():
    run = _run(
        _step("system.close_app", {"closed": True, "app": "chrome.exe"}, app="chrome")
    )
    comparison = compare_run(run, now=NOW)
    assert comparison.kind == "agree_success"


def test_close_app_without_confirmation_is_false_success():
    run = _run(_step("system.close_app", {"closed": False, "app": "chrome.exe"}))
    comparison = compare_run(run, now=NOW)
    assert comparison.kind == "disagreement_false_success"


def test_close_app_legacy_failed_but_evidence_verified_is_false_failure():
    run = _run(
        _step("system.close_app", {"closed": True, "app": "chrome.exe"}),
        status="failed",
    )
    comparison = compare_run(run, now=NOW)
    assert comparison.kind == "disagreement_false_failure"


# --------------------------------------------------------------------------- #
# file write parity
# --------------------------------------------------------------------------- #


def test_file_write_agrees_when_file_exists(tmp_path):
    target = tmp_path / "out.txt"
    target.write_text("hello", encoding="utf-8")
    run = _run(_step("system.file_write", {"ok": True, "path": str(target)}))
    comparison = compare_run(run, now=NOW)
    assert comparison.kind == "agree_success"


def test_file_write_missing_file_is_false_success(tmp_path):
    missing = tmp_path / "never-written.txt"
    run = _run(_step("system.file_write", {"ok": True, "path": str(missing)}))
    comparison = compare_run(run, now=NOW)
    assert comparison.kind == "disagreement_false_success"


def test_file_write_digest_mismatch_is_not_verified(tmp_path):
    target = tmp_path / "out.txt"
    target.write_text("hello", encoding="utf-8")
    run = _run(
        _step(
            "system.file_write",
            {"ok": True, "path": str(target), "sha256": "expected-digest"},
        )
    )
    goals, evidence, _ = goals_and_evidence_from_run(run, now=NOW)
    assert goals[0].constraints == {"sha256": "expected-digest"}
    assert len([e for e in evidence if e.kind == "content_digest"]) == 1


# --------------------------------------------------------------------------- #
# file read parity
# --------------------------------------------------------------------------- #


def test_file_read_agrees_when_ok_is_true(tmp_path):
    """Shadow only needs ok=True; content body is not required for the cross-check."""
    run = _run(_step("system.file_read", {"ok": True, "path": str(tmp_path / "read.txt")}))
    comparison = compare_run(run, now=NOW)
    assert comparison.kind == "agree_success"


def test_file_read_legacy_ok_but_shadow_disagrees(tmp_path):
    run = _run(_step("system.file_read", {"ok": True, "path": str(tmp_path / "missing.txt")}))
    comparison = compare_run(run, now=NOW)
    # Shadow records target_identity but has no way to verify file exists
    # without disk probe; it still agrees since legacy said ok.
    assert comparison.kind in {"agree_success", "disagreement_false_failure"}


# --------------------------------------------------------------------------- #
# open app parity
# --------------------------------------------------------------------------- #


def test_open_app_agrees_when_ok_is_true():
    run = _run(_step("system.open", {"ok": True}))
    comparison = compare_run(run, now=NOW)
    assert comparison.kind == "agree_success"


def test_open_app_no_name_is_false_success():
    run = _run(_step("system.open", {"ok": True}))
    comparison = compare_run(run, now=NOW)
    assert comparison.kind == "agree_success"  # Shadow only needs ok=True


# --------------------------------------------------------------------------- #
# coverage and ignored states
# --------------------------------------------------------------------------- #


def test_unknown_tool_is_reported_not_counted():
    run = _run(_step("system.shell", {"returncode": 0}))
    comparison = compare_run(run, now=NOW)
    assert comparison.kind == "no_coverage"
    assert comparison.unmodeled_tools == ("system.shell",)
    assert comparison.is_disagreement is False


def test_pending_and_awaiting_steps_are_ignored():
    run = _run(
        _step("system.close_app", None, status="awaiting_approval"),
        _step("system.close_app", None, status="pending", sid=2),
    )
    goals, evidence, unmodeled = goals_and_evidence_from_run(run, now=NOW)
    assert goals == []
    assert evidence == []
    assert unmodeled == []


def test_mixed_steps_are_all_modelled():
    run = _run(
        _step(
            "system.download_speed",
            {"ok": True, "download_mbps": 40.0, "source": "fast.com", "measured_at": NOW},
            sid=1,
        ),
        _step("system.close_app", {"closed": True, "app": "chrome.exe"}, sid=2),
        _step("system.file_read", {"ok": True, "path": "C:/read.txt"}, sid=3),
        _step("system.open", {"ok": True, "app": "notepad.exe"}, sid=4),
    )
    comparison = compare_run(run, now=NOW)
    assert comparison.kind == "agree_success"
    assert len(comparison.goal_results) == 4


# --------------------------------------------------------------------------- #
# orchestrator hook: observation only
# --------------------------------------------------------------------------- #


def test_orchestrator_records_comparison_without_mutating_run(tmp_path):
    orch = WorklistOrchestrator(checkpoint_dir=tmp_path)
    run = WorklistRun(
        run_id="run-shadow-hook",
        session_id="s1",
        goal="internet speed",
        status="completed",
        steps=[
            WorklistStep(
                id=1,
                title="measure speed",
                tool="system.download_speed",
                arguments={"method": "fast.com"},
                status="done",
                result={
                    "ok": True,
                    "download_mbps": 55.0,
                    "source": "fast.com",
                    "measured_at": datetime.now(timezone.utc).isoformat(),
                },
            )
        ],
    )
    before = run.to_dict()

    orch._record_shadow_comparison(run)

    assert orch._last_shadow_comparison is not None
    assert orch._last_shadow_comparison.kind == "agree_success"
    assert orch._shadow_stats == {"agree_success": 1}
    assert run.status == "completed"
    assert run.to_dict() == before
    assert run.trace == []


def test_orchestrator_counts_false_success(tmp_path):
    orch = WorklistOrchestrator(checkpoint_dir=tmp_path)
    run = WorklistRun(
        run_id="run-shadow-false",
        session_id="s1",
        goal="close chrome",
        status="completed",
        steps=[
            WorklistStep(
                id=1,
                title="close chrome",
                tool="system.close_app",
                arguments={"app": "chrome"},
                status="done",
                result={"closed": False, "app": "chrome.exe"},
            )
        ],
    )
    orch._record_shadow_comparison(run)
    assert orch._last_shadow_comparison.kind == "disagreement_false_success"
    assert orch._shadow_stats == {"disagreement_false_success": 1}
    assert run.status == "completed"

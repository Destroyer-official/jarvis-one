from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from jarvis_one.desktop.preact_fsm import (
    PreActFSM,
    PreActReplayer,
    PreActState,
    PreActStore,
    compile_run_to_fsm,
    evaluate_predicate,
)
from jarvis_one.desktop.stream_executor import ActionExecutionRecord, StreamRunResult
from jarvis_one.desktop.uia_delta import UIAControl, UIASnapshot


def _record(
    index: int,
    op: str,
    action: dict[str, object],
    *,
    ok: bool = True,
) -> ActionExecutionRecord:
    return ActionExecutionRecord(
        index=index,
        op=op,
        action=action,
        parsed_at=0.0,
        executed_at=0.0,
        latency_ms=0.0,
        route="physical_input",
        result={"ok": ok},
        ok=ok,
    )


def _run(*, ok: bool = True, records: list[ActionExecutionRecord] | None = None) -> StreamRunResult:
    return StreamRunResult(
        ok=ok,
        goal="enter 42",
        model="test",
        turns=1,
        executed=records
        if records is not None
        else [
            _record(0, "type", {"op": "type", "text": "42"}),
            _record(1, "done", {"op": "done", "result": "entered"}),
        ],
    )


def test_compile_requires_complete_successful_run_and_persists_crops(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unverified/failed"):
        compile_run_to_fsm("failed_run", "enter {value}", _run(ok=False), fsm_dir=tmp_path)

    failed = _run()
    failed.failed_steps.append({"op": "type", "error": "dispatch_failed"})
    with pytest.raises(ValueError, match="partially failed"):
        compile_run_to_fsm(
            "enter_value",
            "enter {value}",
            failed,
            slots={"value": "42"},
            fsm_dir=tmp_path,
        )

    done_only = _run(records=[_record(0, "done", {"op": "done", "result": "claimed"})])
    with pytest.raises(ValueError, match="non-confirm action"):
        compile_run_to_fsm("done_only", "do task", done_only, fsm_dir=tmp_path)

    run = _run()
    frame = np.zeros((80, 120, 3), dtype=np.uint8)
    frame[20:40, 30:50] = 255
    fsm, path = compile_run_to_fsm(
        "enter_value",
        "enter {value}",
        run,
        slots={"value": "42"},
        state_predicates=[{"window_title_contains": "Notepad"}, {}],
        state_crops={0: frame},
        fsm_dir=tmp_path,
    )

    assert path.is_file()
    assert (tmp_path / fsm.states["s0"].predicate["visual_crop"]).is_file()
    loaded = PreActStore(tmp_path).match_goal("enter 99")
    assert loaded is not None
    assert loaded[0].slug == "enter_value"
    assert loaded[1] == {"value": "99"}


def test_store_ignores_invalid_persisted_state_graphs(tmp_path: Path) -> None:
    (tmp_path / "broken.json").write_text(
        '{"schema":"jarvis.preact_fsm.v1","slug":"broken","start_state":"missing","states":{}}',
        encoding="utf-8",
    )
    assert PreActStore(tmp_path).list_fsms() == []


def test_compile_can_omit_raw_run_goal_from_persisted_examples(tmp_path: Path) -> None:
    run = _run()
    run.goal = "enter 42"
    fsm, path = compile_run_to_fsm(
        "private_input",
        "enter {value}",
        run,
        slots={"value": "42"},
        fsm_dir=tmp_path,
        examples=[],
    )

    assert fsm.examples == []
    assert "enter 42" not in path.read_text(encoding="utf-8")


def test_predicate_requires_exact_control_value_or_observed_text() -> None:
    predicate = {
        "window_title_contains": "Calculator",
        "process_name": "applicationframehost.exe",
        "control_automation_id": "CalculatorResults",
        "control_value_equals": "63",
    }
    correct = UIASnapshot(
        hwnd=7,
        title="Calculator",
        process_name="ApplicationFrameHost.exe",
        controls=[
            UIAControl(
                key="display",
                control_type="Text",
                name="Display is",
                automation_id="CalculatorResults",
                value="63",
            )
        ],
    )
    wrong = UIASnapshot(
        hwnd=7,
        title="Calculator",
        process_name="ApplicationFrameHost.exe",
        controls=[
            UIAControl(
                key="display",
                control_type="Text",
                name="Display is",
                automation_id="CalculatorResults",
                value="62",
            )
        ],
    )

    assert evaluate_predicate(predicate, snapshot=correct)[0] is True
    valid, reason, _details = evaluate_predicate(predicate, snapshot=wrong)
    assert valid is False
    assert reason == "control_value_mismatch: expected '63'"


class _Executor:
    uia = None
    vision_bus = None

    def __init__(self) -> None:
        self.actions: list[dict[str, object]] = []

    def execute_action(self, action: dict[str, object]) -> tuple[dict[str, object], str]:
        self.actions.append(action)
        return {"ok": True}, "test"


def test_replay_requires_valid_graph_and_terminal_done() -> None:
    executor = _Executor()
    replayer = PreActReplayer(executor=executor, store=PreActStore())

    invalid = PreActFSM(
        slug="invalid",
        name="Invalid",
        goal_pattern="",
        slot_names=[],
        start_state="s0",
        states={"s0": PreActState("s0", action={"op": "type", "text": "42"}, next_state="missing")},
    )
    invalid_result = replayer.replay(invalid, fallback_to_stream=False)
    assert invalid_result["ok"] is False
    assert invalid_result["mode"] == "preact_invalid_fsm"
    assert executor.actions == []

    incomplete = PreActFSM(
        slug="incomplete",
        name="Incomplete",
        goal_pattern="",
        slot_names=[],
        start_state="s0",
        states={"s0": PreActState("s0", action={"op": "type", "text": "42"})},
    )
    incomplete_result = replayer.replay(incomplete, fallback_to_stream=False)
    assert incomplete_result["ok"] is False
    assert incomplete_result["mode"] == "preact_incomplete"
    assert incomplete_result["error"] == "terminal_done_not_reached"

    valid = PreActFSM(
        slug="valid",
        name="Valid",
        goal_pattern="",
        slot_names=[],
        start_state="s0",
        states={
            "s0": PreActState("s0", action={"op": "type", "text": "42"}, next_state="s1"),
            "s1": PreActState("s1", action={"op": "done", "result": "entered"}),
        },
    )
    result = replayer.replay(valid, fallback_to_stream=False)
    assert result["ok"] is True
    assert result["mode"] == "preact_replay"
    assert [step["action"]["op"] for step in result["steps_executed"]] == ["type", "done"]

"""Phase D tests: PreAct FSM compilation, VisualSkill crop matching, Layer 0 replay & GUI-HARVEST."""

from __future__ import annotations

import json
from types import SimpleNamespace
from pathlib import Path

import numpy as np

import jarvis_one.desktop.preact_fsm as preact_fsm_module
import jarvis_one.desktop.stream_executor as stream_executor_module
import jarvis_one.platform.critic_harness as critic_harness_module
from jarvis_one.desktop.preact_fsm import (
    PreActFSM,
    PreActReplayer,
    PreActState,
    PreActStore,
    compile_run_to_fsm,
    match_visual_crop,
)
from jarvis_one.desktop.stream_executor import (
    ActionExecutionRecord,
    HyperdriveStreamExecutor,
    StreamRunResult,
)
from jarvis_one.desktop.uia_delta import UIAControl, UIASnapshot
from jarvis_one.desktop.win32_actuation import HumanInterruptHook, Win32Actuator
from jarvis_one.platform.critic_harness import GroundedCritic, HarnessEvolver
from jarvis_one.platform.semantic_router import build_default_router


def _make_mock_executor(stream_fn=None) -> HyperdriveStreamExecutor:
    hook = HumanInterruptHook()
    act = Win32Actuator(
        interrupt_hook=hook,
        send_input_fn=lambda batch: len(batch),
        cursor_pos_fn=lambda: (100, 100),
        bounds_fn=lambda: (0, 0, 1920, 1080),
        glide_default_ms=0,
    )
    return HyperdriveStreamExecutor(actuator=act, interrupt_hook=hook, stream_fn=stream_fn)


def test_parameterize_slots_recurses_through_nested_actions() -> None:
    from jarvis_one.desktop import preact_fsm as _pfsm

    nested = {
        "op": "type",
        "text": "value=42*19",
        "metadata": ["42*19", {"copy": "42*19"}],
    }
    parameterized = _pfsm._parameterize_slots(nested, {"expr": "42*19"})

    assert parameterized == {
        "op": "type",
        "text": "value={expr}",
        "metadata": ["{expr}", {"copy": "{expr}"}],
    }


def test_compile_parameterize_visual_crop_and_zero_llm_replay(tmp_path: Path) -> None:
    # Build synthetic 720p frame with a crisp target button patch
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    frame[300:360, 500:620] = (40, 180, 240)
    # Add asymmetric texture so TM_CCOEFF_NORMED has strong unique peak
    frame[315:345, 520:560] = (255, 255, 255)
    frame[320:335, 580:605] = (20, 20, 200)

    stream_turn = {"count": 0}

    def emit_actions(_msgs, _model):
        stream_turn["count"] += 1
        if stream_turn["count"] == 1:
            lines = [
                '{"op":"move","x":0.4,"y":0.4}\n',
                '{"op":"type","text":"42*19"}\n',
                '{"op":"press","key":"enter"}\n',
                '{"op":"hotkey","keys":["ctrl","c"]}\n',
                '{"op":"done","result":"copied"}\n',
            ]
        else:
            lines = ['{"op":"done","result":"copied"}\n']
        return iter(lines), {"cache_n": 200, "prompt_n": 40}

    ex = _make_mock_executor(stream_fn=emit_actions)
    before = UIASnapshot(
        hwnd=1,
        title="Calculator",
        process_name="calculator.exe",
        controls=[UIAControl("Text:Display:", "Text", "Display", value="0")],
    )
    after = UIASnapshot(
        hwnd=1,
        title="Calculator",
        process_name="calculator.exe",
        controls=[UIAControl("Text:Display:", "Text", "Display", value="798")],
    )
    snapshots = [before, after]

    def read_snapshot(**_kwargs):
        return snapshots.pop(0) if snapshots else after

    ex.uia.snapshot_foreground = read_snapshot
    run1 = ex.run_stream_goal("calculate 42*19 and copy", check_foreground_drift=False)
    assert run1.ok is True
    assert len(run1.executed) == 5

    # Compile into parameterized PreAct FSM + VisualSkill crop PNG
    preds = [
        {"window_title_contains": "Calculator", "region_norm": [0.38, 0.40, 0.12, 0.12]},
        {"window_title_contains": "Calculator"},
        {"window_title_contains": "Calculator"},
        {"window_title_contains": "Calculator"},
        {},
    ]
    fsm, path = compile_run_to_fsm(
        "calc_expr_copy",
        "calculate {expr} and copy",
        run1,
        slots={"expr": "42*19"},
        state_predicates=preds,
        state_crops={0: frame},
        fsm_dir=tmp_path,
    )
    assert path.is_file()
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["schema"] == "jarvis.preact_fsm.v1"
    assert raw["states"]["s1"]["action"]["text"] == "{expr}"
    crop_rel = raw["states"]["s0"]["predicate"]["visual_crop"]
    crop_path = tmp_path / crop_rel
    assert crop_path.is_file()

    # VisualSkill crop template match must pass fast (<15 ms steady-state with OpenCV; NumPy fallback on CI checks accuracy)
    from jarvis_one.desktop import preact_fsm as _pfsm  # noqa: PLC0415

    _ = match_visual_crop(frame, crop_path, region_norm=(0.38, 0.40, 0.12, 0.12), threshold=0.85)
    mv = match_visual_crop(frame, crop_path, region_norm=(0.38, 0.40, 0.12, 0.12), threshold=0.85)
    assert mv["matched"] is True
    assert mv["score"] > 0.98
    if _pfsm.cv2 is not None:
        assert mv["latency_ms"] < 15.0

    # Layer 0 SemanticRouter discovers and matches repeat goal with NEW slot value (0 LLM calls)
    router = build_default_router()
    assert router.sync_preact_fsms(fsm_dir=tmp_path) == 1
    hit = router.match_preact_fsm("calculate 17*23 and copy")
    assert hit is not None
    assert hit["slug"] == "calc_expr_copy"
    assert hit["slots"] == {"expr": "17*23"}
    assert hit["llm_calls"] == 0

    # Replay via PreActReplayer with 0 LLM calls
    snap_ok = UIASnapshot(
        hwnd=1,
        title="Calculator",
        process_name="ApplicationFrameHost.exe",
        controls=[UIAControl("Button:Copy:", "Button", "Copy")],
    )
    replayer = PreActReplayer(executor=ex, store=PreActStore(fsm_dir=tmp_path))
    rep = replayer.replay(
        hit["fsm"],
        hit["slots"],
        goal="calculate 17*23 and copy",
        fallback_to_stream=False,
        snapshot_fn=lambda: snap_ok,
        frame_fn=lambda: frame,
    )
    assert rep["ok"] is True
    assert rep["mode"] == "preact_replay"
    assert rep["llm_calls"] == 0
    assert rep["elapsed_ms"] < 1500.0
    assert rep["steps_executed"][1]["action"]["text"] == "17*23"


def test_run_smart_auto_compiles_verified_workflow_and_replays_without_llm(
    tmp_path: Path, monkeypatch
) -> None:
    frame_y, frame_x = np.indices((100, 100))
    frame = np.stack(
        (frame_x * 2 % 255, frame_y * 2 % 255, (frame_x + frame_y) * 2 % 255),
        axis=2,
    ).astype(np.uint8)
    before = UIASnapshot(
        hwnd=321,
        title="Calculator",
        process_name="applicationframehost.exe",
        controls=[
            UIAControl(
                key="results",
                control_type="Text",
                name="Display is",
                automation_id="CalculatorResults",
                value="0",
                rect_px=(40, 40, 20, 10),
            )
        ],
    )
    after = UIASnapshot(
        hwnd=321,
        title="Calculator",
        process_name="applicationframehost.exe",
        controls=[
            UIAControl(
                key="results",
                control_type="Text",
                name="Display is",
                automation_id="CalculatorResults",
                value="63",
                rect_px=(40, 40, 20, 10),
            )
        ],
    )

    class FakeUIA:
        def __init__(self) -> None:
            self.snapshots = [before, after]

        def snapshot_foreground(self, **_kwargs):
            return self.snapshots.pop(0) if self.snapshots else after

    class FakeVision:
        def capture_once(self):
            return SimpleNamespace(redacted=False, redacted_reason="", frame=frame)

    class FakeCritic:
        def __init__(self) -> None:
            self.failures = []

        def log_gui_failure(self, **event):
            self.failures.append(event)

    calls = []

    def emit_actions(_messages, _model):
        calls.append(len(calls))
        lines = (
            [
                '{"op":"type","text":"37+26"}\n',
                '{"op":"press","key":"enter"}\n',
                '{"op":"done","result":"Calculated 37 + 26 = 63"}\n',
            ]
            if len(calls) == 1
            else ['{"op":"done","result":"Calculated 37 + 26 = 63"}\n']
        )
        return iter(lines), {}

    sent = []
    executor = HyperdriveStreamExecutor(
        actuator=Win32Actuator(send_input_fn=lambda batch: sent.extend(batch) or len(batch)),
        uia=FakeUIA(),
        vision_bus=FakeVision(),
        stream_fn=emit_actions,
        action_speed="fast",
    )
    executor.critic = FakeCritic()
    monkeypatch.setattr(
        stream_executor_module,
        "get_foreground_window_info",
        lambda: (321, "Calculator", "applicationframehost.exe"),
    )
    monkeypatch.setattr(stream_executor_module, "_get_foreground_hwnd", lambda: 321)
    monkeypatch.setattr(stream_executor_module, "get_virtual_screen_bounds", lambda: (0, 0, 100, 100))
    monkeypatch.setattr(
        preact_fsm_module,
        "get_foreground_window_info",
        lambda: (321, "Calculator", "applicationframehost.exe"),
    )

    first = executor.run_smart("Calculate 37 + 26", fsm_dir=tmp_path)

    assert first["ok"] is True
    assert first["tier"] == "stream_executor"
    assert first["preact_compiled_path"]
    compiled_path = Path(first["preact_compiled_path"])
    persisted = json.loads(compiled_path.read_text(encoding="utf-8"))
    assert persisted["goal_pattern"] == "Calculate 37 + 26"
    assert persisted["examples"] == []
    assert persisted["states"]["s1"]["action"]["op"] == "press"
    crop_rel = persisted["states"]["s2"]["predicate"]["visual_crop"]
    assert (compiled_path.parent / crop_rel).is_file()
    assert persisted["states"]["s2"]["predicate"]["control_value_equals"] == "63"

    before_replay_send_count = len(sent)
    second = executor.run_smart("Calculate 37 + 26", fsm_dir=tmp_path)

    assert second["ok"] is True
    assert second["tier"] == "preact_replay"
    assert second["llm_calls"] == 0
    assert second["elapsed_ms"] < 1500
    assert len(sent) > before_replay_send_count

    monkeypatch.setattr(
        preact_fsm_module,
        "get_foreground_window_info",
        lambda: (999, "Other Window", "other.exe"),
    )
    before_mismatch_send_count = len(sent)
    broken = executor.run_smart("Calculate 37 + 26", fsm_dir=tmp_path)

    assert broken["mode"] == "fallback_stream"
    assert broken["ok"] is False
    assert len(sent) == before_mismatch_send_count
    assert executor.critic.failures
    assert executor.critic.failures[-1]["reason"].startswith("window_title_mismatch")


def test_auto_compile_skips_leading_launch_and_pins_ui_anchor(
    tmp_path: Path, monkeypatch
) -> None:
    frame = np.zeros((100, 100, 3), dtype=np.uint8)
    target_controls = [
        UIAControl(
            key="results",
            control_type="Text",
            name="Display is",
            automation_id="CalculatorResults",
            value="63",
            rect_px=(40, 40, 20, 10),
        )
    ]
    desktop = UIASnapshot(hwnd=111, title="Desktop", process_name="explorer.exe")
    target = UIASnapshot(
        hwnd=321,
        title="Calculator",
        process_name="applicationframehost.exe",
        controls=target_controls,
    )
    records = [
        ActionExecutionRecord(0, "launch", {"op": "launch", "app": "Calculator"}, 0, 0, 1, "api_priority", {"ok": True}, True),
        ActionExecutionRecord(1, "type", {"op": "type", "text": "37+26"}, 0, 0, 1, "physical_input", {"ok": True}, True),
        ActionExecutionRecord(2, "press", {"op": "press", "key": "enter"}, 0, 0, 1, "physical_input", {"ok": True}, True),
        ActionExecutionRecord(3, "done", {"op": "done", "result": "63"}, 0, 0, 1, "control", {"ok": True}, True),
    ]
    run = StreamRunResult(
        ok=True,
        goal="Open Calculator, compute 37 + 26, and verify 63",
        model="gguf-local",
        turns=3,
        summary="63",
        executed=records,
    )

    class FakeVision:
        def capture_once(self):
            return SimpleNamespace(redacted=False, redacted_reason="", frame=frame)

    monkeypatch.setattr(
        stream_executor_module,
        "get_virtual_screen_bounds",
        lambda: (0, 0, 100, 100),
    )
    executor = HyperdriveStreamExecutor(vision_bus=FakeVision())
    executor._auto_compile_verified_run(
        run,
        [desktop, target, target, target],
        fsm_dir=tmp_path,
    )

    assert run.preact_compiled_path
    persisted = json.loads(Path(run.preact_compiled_path).read_text(encoding="utf-8"))
    assert persisted["states"]["s0"]["action"]["op"] == "type"
    assert persisted["states"]["s0"]["predicate"]["control_automation_id"] == "CalculatorResults"
    assert persisted["states"]["s2"]["predicate"]["control_value_equals"] == "63"
    assert len(run.executed) == 4

    wrong_final = UIASnapshot(
        hwnd=321,
        title="Calculator",
        process_name="applicationframehost.exe",
        controls=[
            UIAControl(
                key="expression",
                control_type="Text",
                name="Expression is 37 + 26=",
                automation_id="CalculatorExpression",
            ),
            UIAControl(
                key="results",
                control_type="Text",
                name="Display is 74",
                automation_id="CalculatorResults",
            ),
        ],
    )
    run.summary = "Calculated 37 + 26 = 63"
    run.preact_compiled_path = ""
    executor._auto_compile_verified_run(
        run,
        [desktop, target, target, wrong_final],
        fsm_dir=tmp_path / "incorrect-result",
    )
    assert run.preact_compiled_path == ""
    assert run.preact_compile_error == "auto_compile_skipped:completion_not_confirmed_by_uia"


def test_preact_replay_uses_live_vision_bus_and_default_gui_harvest(
    tmp_path: Path, monkeypatch
) -> None:
    frame = np.zeros((20, 20, 3), dtype=np.uint8)
    buses = []
    matched = True

    class FakeVision:
        def __init__(self, **_kwargs):
            self.stopped = False
            buses.append(self)

        def capture_once(self):
            return SimpleNamespace(redacted=False, redacted_reason="", frame=frame)

        def stop(self):
            self.stopped = True

    def fake_match(_frame, _crop_path, **_kwargs):
        return {"matched": matched}

    monkeypatch.setattr(preact_fsm_module, "LiveVisionBus", FakeVision)
    monkeypatch.setattr(preact_fsm_module, "match_visual_crop", fake_match)
    critic = GroundedCritic(db_path=tmp_path / "critic.sqlite")
    monkeypatch.setattr(critic_harness_module, "GroundedCritic", lambda: critic)

    executor = HyperdriveStreamExecutor()
    replayer = PreActReplayer(
        executor=executor,
        store=PreActStore(fsm_dir=tmp_path),
    )
    fsm = PreActFSM(
        slug="visual_guard",
        name="Visual Guard",
        goal_pattern="verify visual guard",
        slot_names=[],
        start_state="s0",
        states={
            "s0": PreActState(
                state_id="s0",
                predicate={"visual_crop": "reference.png"},
                action={"op": "done", "result": "verified"},
            )
        },
    )
    snapshot = UIASnapshot(hwnd=321, title="Calculator", process_name="applicationframehost.exe")

    success = replayer.replay(
        fsm,
        goal="verify visual guard",
        fallback_to_stream=False,
        snapshot_fn=lambda: snapshot,
    )
    assert success["ok"] is True
    assert buses[-1].stopped is True

    matched = False
    mismatch = replayer.replay(
        fsm,
        goal="verify visual guard",
        fallback_to_stream=False,
        snapshot_fn=lambda: snapshot,
    )
    assert mismatch["mode"] == "preact_mismatch"
    assert mismatch["steps_executed"] == []
    assert mismatch["gui_harvest"]["ok"] is True
    assert buses[-1].stopped is True
    events = critic.history(limit=5)["events"]
    assert events[0]["stage"] == "gui_harvest"
    assert events[0]["failure_class"] == "gui_predicate_mismatch"


def test_preact_branching_and_gui_harvest_fallback(tmp_path: Path) -> None:
    db = tmp_path / "critic.sqlite"
    critic = GroundedCritic(db_path=db)
    evolver = HarnessEvolver(db_path=db)

    # Conditional branch FSM
    fsm_br = PreActFSM(
        slug="branch_demo",
        name="Branch Demo",
        goal_pattern="run branch demo",
        slot_names=[],
        start_state="s0",
        states={
            "s0": PreActState(
                state_id="s0",
                predicate={"window_title_contains": "App"},
                branches=[{"when": {"control_name": "Skip"}, "goto": "s2"}],
                action={"op": "press", "key": "tab"},
                next_state="s1",
            ),
            "s1": PreActState(state_id="s1", action={"op": "done", "result": "normal"}),
            "s2": PreActState(state_id="s2", action={"op": "done", "result": "branched"}),
        },
    )
    ex = _make_mock_executor(
        stream_fn=lambda msgs, model: (
            iter(['{"op":"done","result":"recovered"}\n']),
            {"cache_n": 100, "prompt_n": 20},
        )
    )
    replayer = PreActReplayer(executor=ex, store=PreActStore(fsm_dir=tmp_path), critic=critic)

    # Branch taken when control 'Skip' is present
    snap_skip = UIASnapshot(hwnd=1, title="My App", process_name="app.exe", controls=[UIAControl("Button:Skip:", "Button", "Skip")])
    res_br = replayer.replay(fsm_br, {}, snapshot_fn=lambda: snap_skip, fallback_to_stream=False)
    assert res_br["ok"] is True
    assert res_br["steps_executed"][0]["action"]["result"] == "branched"

    # Mismatch triggers fallback, but a done-only response cannot claim recovery.
    snap_wrong = UIASnapshot(hwnd=2, title="Other Window", process_name="other.exe", controls=[])
    bad_frame = np.zeros((200, 320, 3), dtype=np.uint8)
    for _ in range(2):
        fb = replayer.replay(
            fsm_br,
            {},
            goal="run branch demo",
            fallback_to_stream=True,
            snapshot_fn=lambda: snap_wrong,
            frame_fn=lambda: bad_frame,
        )
        assert fb["mode"] == "fallback_stream"
        assert fb["ok"] is False
        assert fb["llm_calls"] == 1
        assert fb["stream_result"]["failed_steps"][0]["error"] == "completion_without_actions"

    # GUI-HARVEST detects recurring failure pattern and reports git checkpoint readiness
    prop = evolver.propose_gui_harvest_updates(min_occurrences=2)
    assert prop["ok"] is True
    assert prop["rollback_ready"] is True
    assert prop["summary"]["total_gui_failures"] == 2
    assert len(prop["proposals"]) == 1
    assert prop["proposals"][0]["fsm_slug"] == "branch_demo"
    assert prop["proposals"][0]["state_id"] == "s0"
    assert prop["proposals"][0]["requires_pytest_gate"] is True

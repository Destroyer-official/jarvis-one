"""Phase D tests: PreAct FSM compilation, VisualSkill crop matching, Layer 0 replay & GUI-HARVEST."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from jarvis_one.desktop.preact_fsm import (
    PreActFSM,
    PreActReplayer,
    PreActState,
    PreActStore,
    compile_run_to_fsm,
    match_visual_crop,
)
from jarvis_one.desktop.stream_executor import HyperdriveStreamExecutor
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


def test_compile_parameterize_visual_crop_and_zero_llm_replay(tmp_path: Path) -> None:
    # Build synthetic 720p frame with a crisp target button patch
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    frame[300:360, 500:620] = (40, 180, 240)
    # Add asymmetric texture so TM_CCOEFF_NORMED has strong unique peak
    frame[315:345, 520:560] = (255, 255, 255)
    frame[320:335, 580:605] = (20, 20, 200)

    ex = _make_mock_executor(
        stream_fn=lambda msgs, model: (
            iter([
                '{"op":"move","x":0.4,"y":0.4}\n',
                '{"op":"type","text":"42*19"}\n',
                '{"op":"press","key":"enter"}\n',
                '{"op":"hotkey","keys":["ctrl","c"]}\n',
                '{"op":"done","result":"copied"}\n',
            ]),
            {"cache_n": 200, "prompt_n": 40},
        )
    )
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

    # Mismatch triggers automatic fallback to stream_executor AND logs GUI-HARVEST evidence twice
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
        assert fb["ok"] is True
        assert fb["llm_calls"] == 1

    # GUI-HARVEST detects recurring failure pattern and reports git checkpoint readiness
    prop = evolver.propose_gui_harvest_updates(min_occurrences=2)
    assert prop["ok"] is True
    assert prop["rollback_ready"] is True
    assert prop["summary"]["total_gui_failures"] == 2
    assert len(prop["proposals"]) == 1
    assert prop["proposals"][0]["fsm_slug"] == "branch_demo"
    assert prop["proposals"][0]["state_id"] == "s0"
    assert prop["proposals"][0]["requires_pytest_gate"] is True

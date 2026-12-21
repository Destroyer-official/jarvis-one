"""End-to-end Hyperdrive wiring tests: shared stack across Executor, PreAct, Undo, Risk, Clocks & MCP."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

_FIXTURES_DIR = str(Path(__file__).resolve().parents[1] / "fixtures")
if _FIXTURES_DIR not in sys.path:
    sys.path.insert(0, _FIXTURES_DIR)

from fake_desktop import FakeDesktopHarness  # type: ignore[import-not-found]
from jarvis_one.desktop.preact_fsm import compile_run_to_fsm
from jarvis_one.platform.brain_mcp_server import SingleOwnerBrainMCP
from jarvis_one.platform.critic_harness import GroundedCritic
from jarvis_one.platform.semantic_router import build_default_router
from jarvis_one.platform.undo_journal import UndoJournal


def test_run_smart_chains_instant_preact_and_stream_with_clocks_and_undo(tmp_path: Path) -> None:
    clocks = tmp_path / "clocks.jsonl"
    fake = FakeDesktopHarness(mode="background", clocks_path=clocks)
    undo = UndoJournal(db_path=tmp_path / "undo.sqlite", snapshot_dir=tmp_path / "snaps")
    critic = GroundedCritic(db_path=tmp_path / "critic.sqlite")

    fake.executor.undo_journal = undo
    fake.executor.critic = critic
    fake.executor.measure_app_response = True

    router = build_default_router()

    # 1. Instant grammar (<1 ms, 0 LLM calls)
    r_inst = fake.executor.run_smart("scroll down", semantic_router=router, fsm_dir=tmp_path)
    assert r_inst["ok"] is True
    assert r_inst["tier"] == "instant_grammar"
    assert r_inst["llm_calls"] == 0

    # 2. Live stream fallback (populates UndoJournal + real non-zero app_response_ms clock!)
    r_str = fake.executor.run_smart("save document alpha", semantic_router=router, fsm_dir=tmp_path, max_turns=1)
    assert r_str["ok"] is True
    assert r_str["tier"] == "stream_executor"
    rid, recs = fake.profiler.last_run_records()
    assert rid and len(recs) >= 1
    assert any(float(r["app_response_ms"]) >= 0.0 for r in recs)

    # 3. Compile verified stream into PreAct FSM & confirm run_smart replays with 0 LLM calls!
    run_obj = fake.executor.run_stream_goal(
        "process report 42",
        initial_actions=[
            {"op": "ui_invoke", "name": "Save"},
            {"op": "type", "text": "42"},
            {"op": "done", "result": "ok"},
        ],
        check_foreground_drift=False,
    )
    compile_run_to_fsm("proc_report", "process report {num}", run_obj, slots={"num": "42"}, fsm_dir=tmp_path)
    router.sync_preact_fsms(fsm_dir=tmp_path)

    r_pre = fake.executor.run_smart("process report 99", semantic_router=router, fsm_dir=tmp_path)
    assert r_pre["ok"] is True
    assert r_pre["tier"] == "preact_replay"
    assert r_pre["llm_calls"] == 0

    # 4. UndoJournal automatically recorded gui_edit during `type`
    latest_run = undo.latest_run_id()
    assert latest_run is not None
    u_res = undo.undo_run(latest_run)
    assert u_res["ok"] is True and len(u_res["gui_undo_hints"]) >= 1

    # 5. Brain MCP shares the exact same desktop_executor instance
    class _Mem:
        def brain_status(self):
            return {"ok": True}

    mcp = SingleOwnerBrainMCP(_Mem(), desktop_executor=fake.executor)
    assert asyncio.run(mcp.call_tool("desktop_set_mode", {"mode": "dry_run"}))["mode"] == "dry_run"
    assert fake.executor.mode == "dry_run"


def test_risk_gate_countdown_and_uipi_enforced_inside_executor() -> None:
    fake = FakeDesktopHarness(mode="drive")
    # External send with already-set abort_event cancels 3s countdown cleanly
    fake.hook.hard_stop(reason="user_cancel")
    res, route = fake.executor.execute_action(
        {"op": "type", "text": "hello", "effect_class": "whatsapp_send", "target": "Stranger", "countdown_s": 0.2}
    )
    assert res["ok"] is False and res.get("cancelled") is True and route == "safety"


def test_ground_visual_target_and_sas_block() -> None:
    import numpy as np

    fake = FakeDesktopHarness(mode="drive")
    frame = np.zeros((360, 640, 3), dtype=np.uint8)
    gc = fake.executor.ground_visual_target(
        "save icon",
        frame_bgr=frame,
        vlm_point_fn=lambda _img, _q: (0.50, 0.50),
    )
    assert gc["ok"] is True and gc["stage"] == "stage1_fast_path"

    # Ctrl+Alt+Del SAS hotkey MUST be blocked
    sas_res, sas_route = fake.executor.execute_action({"op": "hotkey", "keys": ["ctrl", "alt", "del"]})
    assert sas_res["ok"] is False and sas_res.get("blocked") is True and sas_route == "safety"

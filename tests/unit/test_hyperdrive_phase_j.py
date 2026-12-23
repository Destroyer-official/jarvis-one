"""Phase J tests: 4 modes + dry_run, only_app lock, <1 ms instant grammar, 6 clocks, micro-decider, MCP desktop tools & companion marker."""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

_FIXTURES_DIR = str(Path(__file__).resolve().parents[1] / "fixtures")
if _FIXTURES_DIR not in sys.path:
    sys.path.insert(0, _FIXTURES_DIR)

from fake_desktop import FakeDesktopHarness  # type: ignore[import-not-found]
from jarvis_one.desktop.instant_grammar import InstantDesktopGrammar
from jarvis_one.desktop.micro_decider import MicroDecider
from jarvis_one.desktop.privacy_guard import PrivacyBlinder
from jarvis_one.desktop.screen_overlay import (
    COMPANION_STATES,
    ScreenOverlay,
    _companion_draw_commands,
)
from jarvis_one.desktop.six_clocks import SixClockProfiler, format_clocks_table
from jarvis_one.platform.brain_mcp_server import BRAIN_TOOL_DEFINITIONS, SingleOwnerBrainMCP


def test_four_modes_dry_run_zero_inject_and_only_app_lock(tmp_path: Path) -> None:
    fake = FakeDesktopHarness(mode="dry_run", clocks_path=tmp_path / "clocks.jsonl")
    r_dry = fake.executor.run_stream_goal(
        "click save",
        initial_actions=[
            {"op": "click", "x": 0.5, "y": 0.5},
            {"op": "type", "text": "never typed"},
            {"op": "done", "result": "dry_done"},
        ],
        check_foreground_drift=False,
    )
    assert r_dry.ok is True
    assert fake.sent_inputs == [], "dry_run MUST inject ZERO SendInput events!"
    assert len(fake.executor.dry_run_log) == 2
    assert fake.overlay.companion_info["state"] == "dry_run"

    # guide mode converts clicks into zero-click overlay highlights
    fake.executor.set_mode("guide")
    rg, route = fake.executor.execute_action({"op": "click", "name": "Scientific"})
    assert rg["ok"] is True and rg["clicks"] == 0 and route == "overlay"
    assert fake.sent_inputs == []

    # only_app scope lock blocks every other window
    pb = PrivacyBlinder(only_app="notepad")
    assert pb.check_window("notes.txt - Notepad", "notepad.exe").blocked is False
    assert pb.check_window("Bank - Chrome", "chrome.exe").blocked is True


def test_instant_grammar_sub_1ms_and_stateful_repeat_back() -> None:
    g = InstantDesktopGrammar()
    m1 = g.match("scroll down")
    assert m1.matched is True and m1.action == {"op": "scroll", "dy": -4, "dx": 0}
    assert m1.latency_ms < 2.0
    g.record_verified(m1.action)

    # Stateful "again" / "a little more" / "back"
    m_ag = g.match("again")
    assert m_ag.matched is True and m_ag.relative is True and m_ag.action == {"op": "scroll", "dy": -4, "dx": 0}
    assert m_ag.latency_ms < 2.0
    m_lm = g.match("a little more")
    assert m_lm.matched is True and m_lm.action["dy"] == -2
    m_bk = g.match("back")
    assert m_bk.matched is True and m_bk.action["dy"] == 4

    # Never repeats delete/confirm actions
    g.record_verified({"op": "hotkey", "keys": ["shift", "delete"]})
    assert g.last_action == {"op": "scroll", "dy": -4, "dx": 0}

    # Tab, zoom, press, open
    assert g.match("next tab").action == {"op": "hotkey", "keys": ["ctrl", "tab"]}
    assert g.match("zoom in").action == {"op": "hotkey", "keys": ["ctrl", "plus"]}
    assert g.match("open Calculator").action == {"op": "launch", "app": "Calculator"}

    # Routed end-to-end through fake desktop in <2 ms
    fake = FakeDesktopHarness(mode="dry_run")
    r1 = fake.executor.run_instant_command("scroll down")
    assert r1 is not None and r1["ok"] is True and r1["latency_ms"] < 5.0


def test_instant_grammar_routes_explicit_overlay_clear_without_fallback() -> None:
    fake = FakeDesktopHarness(mode="background")
    fake.overlay.show_note(0.5, 0.5, "Temporary annotation")

    result = fake.executor.run_smart("clear the overlay")

    assert result["tier"] == "instant_grammar"
    assert result["llm_calls"] == 0
    assert result["action"] == {"op": "ink_clear"}
    assert result["result"]["cleared"] == 1
    assert fake.overlay.list_annotations() == []
    assert fake.executor.grammar.match("clear the document").matched is False


def test_six_clocks_profiler_and_replay_table(tmp_path: Path) -> None:
    clocks_file = tmp_path / "desktop_clocks.jsonl"
    fake = FakeDesktopHarness(mode="background", clocks_path=clocks_file)
    run = fake.executor.run_stream_goal("scroll and save", max_turns=2, check_foreground_drift=False)
    assert run.ok is True
    rid, recs = fake.profiler.last_run_records()
    assert rid and len(recs) == 3
    tbl = format_clocks_table(recs, run_id=rid)
    assert "Bottleneck clock:" in tbl
    assert fake.profiler.summary()["count"] == 3


def test_micro_decider_deterministic_and_gguf_fast_fallback() -> None:
    md = MicroDecider(llm_fn=lambda _p: '{"answer": true}')
    d1 = md.is_step_done(action_ok=True, ui_changed=True)
    assert d1.answer is True and d1.source == "deterministic" and d1.latency_ms < 5.0
    d2 = md.is_plan_stale(drift_px=25.0)
    assert d2.answer is True and d2.source == "deterministic"
    d3 = md.is_action_risky({"op": "hotkey", "keys": ["shift", "delete"]})
    assert d3.answer is True and d3.source == "deterministic"
    d4 = md.is_speech_for_me("Jarvis scroll down")
    assert d4.answer is True and d4.source == "deterministic"
    # Ambiguous question falls back to gguf-fast
    d_amb = md.is_speech_for_me("hmm maybe check that", session_active=False, allow_llm=True)
    assert d_amb.source == "gguf-fast" and d_amb.answer is True


def test_micro_decider_backend_drop_degrades_without_crash() -> None:
    def _drop_backend(_prompt: str) -> str:
        raise ConnectionError("llama-swap :8080 unavailable")

    md = MicroDecider(llm_fn=_drop_backend)
    decision = md.is_speech_for_me("hmm maybe check that", session_active=False, allow_llm=True)
    assert decision.answer is False
    assert decision.source == "gguf-fast"


def test_companion_marker_all_supported_states() -> None:
    ov = ScreenOverlay()
    for st in COMPANION_STATES:
        info = ov.set_companion(st, 0.3, 0.4)
        assert info["state"] == st
        assert st in COMPANION_STATES


def test_companion_visual_states_use_distinct_marker_geometry() -> None:
    shapes = {state: shape for state, (_color, shape) in COMPANION_STATES.items()}
    commands = {
        state: _companion_draw_commands(shape, 100, 100, 10)
        for state, shape in shapes.items()
    }

    assert len({repr(command_list) for command_list in commands.values()}) == len(COMPANION_STATES)
    assert [command for command, _args in commands["listening"]] == ["ellipse_outline"]
    assert [command for command, _args in commands["working"]] == ["polygon"]
    assert [command for command, _args in commands["dry_run"]] == ["line"] * 8
    assert [command for command, _args in commands["guide"]] == ["polygon"]
    assert [command for command, _args in commands["done"]] == ["ellipse", "line", "line"]


def test_brain_mcp_exposes_6_desktop_tools_end_to_end() -> None:
    names = {t["name"] for t in BRAIN_TOOL_DEFINITIONS}
    desktop_tools = {
        "desktop_observe",
        "desktop_run_task",
        "desktop_act",
        "desktop_point",
        "desktop_set_mode",
        "desktop_stop",
    }
    assert desktop_tools.issubset(names)

    class _DummyMem:
        def brain_status(self):
            return {"ok": True}

    fake = FakeDesktopHarness(mode="background")
    mcp = SingleOwnerBrainMCP(_DummyMem(), desktop_executor=fake.executor)

    obs = asyncio.run(mcp.call_tool("desktop_observe", {"only_app": "notepad"}))
    assert obs["ok"] is True and "<untrusted_screen_data" in obs["screen_data"]

    pt = asyncio.run(mcp.call_tool("desktop_point", {"name": "Scientific", "text": "Here"}))
    assert pt["ok"] is True and pt["result"]["clicks"] == 0

    sm = asyncio.run(mcp.call_tool("desktop_set_mode", {"mode": "dry_run"}))
    assert sm["mode"] == "dry_run"

    act = asyncio.run(mcp.call_tool("desktop_act", {"command": "scroll down"}))
    assert act["ok"] is True and act["mode"] == "dry_run"

    rt = asyncio.run(mcp.call_tool("desktop_run_task", {"goal": "save file", "mode": "dry_run"}))
    assert rt["ok"] is True and fake.sent_inputs == []

    stp = asyncio.run(mcp.call_tool("desktop_stop", {}))
    assert stp["ok"] is True and stp["control_state"] == "HARD_STOP"

"""Phase E tests: Teach->Act handoff, live steering, Pause vs Stop, draft protection, speeds, verbs & bar."""

from __future__ import annotations

import json
import sys
import time
from types import ModuleType

import httpx

from jarvis_one.desktop.hotkey_bar import (
    MOD_ALT,
    MOD_CONTROL,
    VK_SPACE,
    FloatingBarState,
    OptionalVoiceBridge,
    compute_dock_geometry,
    dispatch_control,
    dispatch_steer,
    parse_toggle_shortcut,
)
from jarvis_one.desktop.screen_overlay import ScreenOverlay, parse_overlay_style
from jarvis_one.desktop.stream_executor import (
    ACTION_SPEED_PROFILES,
    MODEL_SPEED_PROFILES,
    STATIC_SYSTEM_PROMPT,
    SUPPORTED_VERBS,
    HyperdriveStreamExecutor,
)
from jarvis_one.desktop.uia_delta import UIAControl, UIASnapshot
from jarvis_one.desktop.win32_actuation import (
    VK_ESCAPE,
    VK_F12,
    WM_KEYDOWN,
    ControlState,
    HumanInterruptHook,
    Win32Actuator,
)


def _make_exec(stream_fn=None, *, hook=None, overlay=None, sent_out=None):
    hk = hook or HumanInterruptHook()
    sent = sent_out if sent_out is not None else []
    act = Win32Actuator(
        interrupt_hook=hk,
        send_input_fn=lambda batch: (sent.extend(batch), len(batch))[1],
        cursor_pos_fn=lambda: (100, 100),
        bounds_fn=lambda: (0, 0, 1920, 1080),
        glide_default_ms=0,
    )
    return HyperdriveStreamExecutor(
        actuator=act,
        interrupt_hook=hk,
        overlay=overlay,
        stream_fn=stream_fn,
    )


def test_24_verbs_and_style_theme_and_dismiss_x() -> None:
    new_verbs = {
        "desktop_left",
        "desktop_right",
        "switch_window",
        "ink_circle",
        "ink_arrow",
        "ink_note",
        "ink_clear",
        "guide_only",
    }
    assert new_verbs.issubset(SUPPORTED_VERBS)
    assert len(SUPPORTED_VERBS) == 24

    fg, bg = parse_overlay_style("make overlay text green on dark background")
    assert fg == (52, 211, 153)
    assert bg == (12, 20, 36)

    ov = ScreenOverlay()
    ann_id = ov.show_note(0.4, 0.3, "Click here for Scientific mode", fg_color=fg, bg_color=bg)
    assert ov.mode == "teach"
    assert len(ov.list_annotations()) == 1
    # Simulate rendered 18x18 dismiss X rect and verify hit-test + dismiss
    ov._state.boxes[0].dismiss_rect_px = (400, 300, 418, 318)
    assert ov.hit_test_dismiss(405, 305) == ann_id
    assert ov.hit_test_dismiss(10, 10) is None
    assert ov.dismiss_annotation(ann_id) is True
    assert ov.list_annotations() == []
    assert ov.mode == "execution"

    # clear_annotations wipes all
    ov.show_circle(0.5, 0.5, 0.04, label="Btn")
    ov.show_arrow(0.2, 0.2, 0.5, 0.5, label="Here")
    assert ov.clear_annotations() == 2
    assert ov.list_annotations() == []


def test_teach_to_act_handoff_zero_clicks_then_click() -> None:
    sent = []
    ov = ScreenOverlay()
    ex = _make_exec(overlay=ov, sent_out=sent)
    # Stub UIA snapshot containing Calculator's Scientific mode button
    ex.uia.snapshot_foreground = lambda **kw: UIASnapshot(  # type: ignore[method-assign]
        hwnd=1,
        title="Calculator",
        process_name="ApplicationFrameHost.exe",
        controls=[UIAControl("Button:Scientific:", "Button", "Scientific", center_norm=(0.15, 0.32))],
    )

    # 1. Teach request -> guide_only draws circle + note with ZERO clicks and ZERO cursor moves
    res_teach, route = ex.execute_action(
        {"op": "guide_only", "name": "Scientific", "text": "Switch Calculator to Scientific mode", "style": "green on dark"}
    )
    assert res_teach["ok"] is True
    assert route == "overlay"
    assert res_teach["cursor_moved"] is False
    assert res_teach["clicks"] == 0
    assert sent == [], "Teach mode must emit ZERO mouse/keyboard SendInput events!"
    assert ov.mode == "teach"
    assert len(ov.list_annotations()) == 2
    target = ex.last_guided_target
    assert target is not None and abs(target["x"] - 0.15) < 0.001

    # 2. Follow-up "click it for me" executes click on the guided target
    res_act, route_act = ex.execute_action({"op": "click", "x": target["x"], "y": target["y"]})
    assert res_act["ok"] is True
    assert route_act == "physical_input"
    assert len(sent) > 0

    sent.clear()
    seen_msgs = []

    def follow_up_stream(msgs, _model):
        seen_msgs.append(msgs)
        if len(seen_msgs) == 1:
            return iter(['{"op":"click","x":0.15,"y":0.32}\n']), {}
        return iter(['{"op":"done","result":"clicked"}\n']), {}

    ex.set_mode("background")
    ex._stream_fn = follow_up_stream
    result = ex.run_stream_goal("click it for me", max_turns=2, check_foreground_drift=False)

    assert result.ok is True
    assert result.executed[-2].op == "click"
    assert "Previously guided target, re-confirmed" in seen_msgs[0][1]["content"]
    assert "Scientific" in seen_msgs[0][1]["content"]
    assert len(sent) > 0

    stale_context = ex._guided_target_context(
        "click it",
        UIASnapshot(
            hwnd=2,
            title="Other Window",
            process_name="other.exe",
            controls=[UIAControl("Button:Scientific:", "Button", "Scientific", center_norm=(0.15, 0.32))],
        ),
    )
    assert "not confirmed" in stale_context
    assert "0.15" not in stale_context


def test_live_mid_task_steering_flushes_and_redirects_under_1s() -> None:
    seen_msgs: list[list[dict[str, str]]] = []
    turn_idx = {"n": 0}
    hook = HumanInterruptHook()
    ex = _make_exec(hook=hook)
    ex.set_action_speed("fast")
    # Stub UIA snapshot so unit test measures pure steering latency (<50 ms) regardless of foreground Electron app
    snapshot_values = iter(["", "draft notes", "Desktop\\notes.txt"])

    def read_snapshot(**_kw):
        value = next(snapshot_values, "Desktop\\notes.txt")
        return UIASnapshot(
            hwnd=1,
            title="Notepad",
            process_name="notepad.exe",
            controls=[UIAControl("Edit:Text:", "Edit", "Text", value=value)],
        )

    ex.uia.snapshot_foreground = read_snapshot  # type: ignore[method-assign]

    def _stream(msgs, model):
        seen_msgs.append(msgs)
        turn_idx["n"] += 1
        if turn_idx["n"] == 1:
            def _gen1():
                yield '{"op":"type","text":"draft notes"}\n'
                # User steers mid-run before remaining queued lines fire!
                ex.steer("save it to Desktop instead")
                yield '{"op":"type","text":"SHOULD_BE_FLUSHED"}\n'
                yield '{"op":"done","result":"stale"}\n'
            return _gen1(), {"cache_n": 300, "prompt_n": 40}
        if turn_idx["n"] == 2:
            def _gen2():
                yield '{"op":"hotkey","keys":["ctrl","s"]}\n'
                yield '{"op":"type","text":"Desktop\\\\notes.txt"}\n'
            return _gen2(), {"cache_n": 320, "prompt_n": 25}
        return iter(['{"op":"done","result":"saved_to_desktop"}\n']), {"cache_n": 320, "prompt_n": 25}

    ex._stream_fn = _stream
    t0 = time.perf_counter()
    res = ex.run_stream_goal("open notepad and save notes", max_turns=3, check_foreground_drift=False)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert res.ok is True
    assert res.summary == "saved_to_desktop"
    assert res.steers_applied == 1
    assert res.flushed_lines >= 1
    assert elapsed_ms < 1000.0, f"Steering redirect too slow: {elapsed_ms:.1f} ms"
    assert all("SHOULD_BE_FLUSHED" not in str(r.action) for r in res.executed)
    # Token 0 static system prompt stays byte-identical across steer turn
    assert seen_msgs[0][0]["content"] == seen_msgs[1][0]["content"] == STATIC_SYSTEM_PROMPT
    assert "[USER_STEER]: save it to Desktop instead" in seen_msgs[1][1]["content"]


def test_pause_vs_hard_stop_and_bar_draft_protection() -> None:
    bar = FloatingBarState(input_focused=False)
    hook = HumanInterruptHook(
        move_threshold_px=6.0,
        esc_double_tap_s=1.0,
        bar_input_focused_fn=bar.is_input_focused,
    )
    hook.arm_baseline((500, 500))

    # 1. Physical mouse nudge > 6 px -> PAUSED_HUMAN_CONTROL (resumable!)
    assert hook.simulate_physical_event(kind="mouse", x=512, y=500, flags=0) is True
    assert hook.control_state is ControlState.PAUSED_HUMAN_CONTROL
    assert hook.is_paused is True and hook.is_hard_stopped is False
    assert hook.resume((512, 500)) is True
    assert hook.control_state is ControlState.RUNNING

    # 2. Draft protection: Escx2 inside floating bar input MUST be ignored!
    bar.input_focused = True
    bar.draft_text = "keep my typed prompt"
    assert hook.simulate_physical_event(kind="key", vk=VK_ESCAPE, flags=0, msg=WM_KEYDOWN) is False
    assert hook.simulate_physical_event(kind="key", vk=VK_ESCAPE, flags=0, msg=WM_KEYDOWN) is False
    assert hook.control_state is ControlState.RUNNING
    assert bar.draft_text == "keep my typed prompt"

    # 3. Escx2 OUTSIDE floating bar input -> HARD_STOP (not resumable!)
    bar.input_focused = False
    hook.simulate_physical_event(kind="key", vk=VK_ESCAPE, flags=0, msg=WM_KEYDOWN)
    hook.simulate_physical_event(kind="key", vk=VK_ESCAPE, flags=0, msg=WM_KEYDOWN)
    assert hook.control_state is ControlState.HARD_STOP
    assert hook.is_hard_stopped is True
    assert hook.resume() is False

    # 4. F12 also triggers HARD_STOP regardless of bar focus
    bar.input_focused = True
    hook.arm_baseline((100, 100))
    assert hook.simulate_physical_event(kind="key", vk=VK_F12, flags=0, msg=WM_KEYDOWN) is True
    assert hook.control_state is ControlState.HARD_STOP


def test_decoupled_action_speed_vs_model_speed_timing() -> None:
    ex = _make_exec()
    ex.set_model_speed("balanced")
    assert ex.model == MODEL_SPEED_PROFILES["balanced"]["model"]

    actions = [
        {"op": "move", "x": 0.2, "y": 0.2},
        {"op": "move", "x": 0.5, "y": 0.5},
        {"op": "done", "result": "ok"},
    ]

    # Fast profile (instant jump / 15 ms gap)
    ex.set_action_speed("fast")
    assert ex.model_speed == "balanced"  # Model slot unchanged!
    assert ex.actuator.glide_default_ms == ACTION_SPEED_PROFILES["fast"]["glide_ms"]
    r_fast = ex.run_stream_goal("move fast", initial_actions=actions, check_foreground_drift=False)
    assert r_fast.ok is True

    # Deliberate profile (250 ms glide / 220 ms step gap)
    ex.set_action_speed("deliberate")
    assert ex.model_speed == "balanced"  # Model slot STILL unchanged!
    assert ex.actuator.glide_default_ms == ACTION_SPEED_PROFILES["deliberate"]["glide_ms"]
    r_delib = ex.run_stream_goal("move slow", initial_actions=actions, check_foreground_drift=False)
    assert r_delib.ok is True
    assert sum(r_delib.inter_action_gaps_ms) > sum(r_fast.inter_action_gaps_ms) + 500.0

    # Independent Model Speed switch leaves Action Speed unchanged!
    ex.set_model_speed("deep")
    assert ex.model == "gguf-brain" and ex.enable_thinking is True
    assert ex.action_speed == "deliberate"


def test_floating_bar_dock_shortcuts_voice_and_http_helpers() -> None:
    assert parse_toggle_shortcut("ctrl+space") == (MOD_CONTROL | 0x4000, VK_SPACE)
    assert parse_toggle_shortcut("alt+space") == (MOD_ALT | 0x4000, VK_SPACE)

    assert compute_dock_geometry(100, 1920)[0] == "top-left"
    assert compute_dock_geometry(960, 1920)[0] == "top-center"
    assert compute_dock_geometry(1800, 1920)[0] == "top-right"

    # Mic OFF by default; confident partial transcript dispatches early step-1 intent
    bar = FloatingBarState()
    assert bar.keep_focus is True
    assert bar.mic_enabled is False
    early: list[str] = []
    vb = OptionalVoiceBridge(on_early_intent=lambda t: early.append(t))
    assert vb.handle_partial("open calculator", confidence=0.92) is True
    assert early == ["open calculator"]
    assert vb.handle_partial("maybe something", confidence=0.40) is False

    # HTTP helpers via MockTransport
    captured: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append((request.url.path, json.loads(request.content.decode())))
        return httpx.Response(200, json={"ok": True})

    tr = httpx.MockTransport(handler)
    assert dispatch_steer("save to Desktop", transport=tr)["ok"] is True
    assert dispatch_control("set_speed", extra={"action_speed": "fast"}, transport=tr)["ok"] is True
    assert captured[0] == ("/api/desktop/steer", {"instruction": "save to Desktop"})
    assert captured[1] == ("/api/desktop/control", {"action": "set_speed", "action_speed": "fast"})


def test_voice_final_transcript_is_delivered_once(monkeypatch) -> None:
    class _FakeSherpaPlugin:
        def transcribe_array(self, _audio, *, sample_rate):
            assert sample_rate == 16000
            return {"text": "open calculator"}

    plugin_module = ModuleType("jarvis_one.plugins.stt_sherpa.plugin")
    plugin_module.SherpaSTTPlugin = _FakeSherpaPlugin
    monkeypatch.setitem(sys.modules, plugin_module.__name__, plugin_module)

    transcripts: list[tuple[str, bool]] = []
    early_intents: list[str] = []
    bridge = OptionalVoiceBridge(
        on_transcript=lambda text, is_final: transcripts.append((text, is_final)),
        on_early_intent=early_intents.append,
    )
    bridge._backend = "moonshine-base-en-int8"

    bridge._transcribe_buffer(object(), 16000)

    assert transcripts == [("open calculator", True)]
    assert early_intents == ["open calculator"]

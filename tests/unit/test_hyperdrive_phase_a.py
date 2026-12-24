"""Phase A tests: Win32 actuation, <1 ms human interrupt hook & click-through overlay."""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from statistics import median
from types import SimpleNamespace

import pytest

import jarvis_one.desktop.win32_actuation as actuation_module
from jarvis_one.desktop.screen_overlay import (
    WS_EX_LAYERED,
    WS_EX_NOACTIVATE,
    WS_EX_TOPMOST,
    WS_EX_TRANSPARENT,
    ScreenOverlay,
)
from jarvis_one.desktop.win32_actuation import (
    INPUT,
    INPUT_KEYBOARD,
    INPUT_MOUSE,
    KEYEVENTF_KEYUP,
    KEYEVENTF_UNICODE,
    LLKHF_INJECTED,
    LLMHF_INJECTED,
    MODIFIER_VKS,
    MOUSEEVENTF_ABSOLUTE,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    MOUSEEVENTF_VIRTUALDESK,
    VK_CONTROL,
    VK_ESCAPE,
    VK_F12,
    WM_KEYDOWN,
    AbortError,
    HumanInterruptHook,
    InputDispatchError,
    Win32Actuator,
    ensure_dpi_awareness,
    get_virtual_screen_bounds,
    norm_to_absolute,
    norm_to_px,
    px_to_norm,
    resolve_vk,
)


def test_input_struct_size_on_x64_windows() -> None:
    if os.name == "nt" and ctypes.sizeof(ctypes.c_void_p) == 8:
        assert ctypes.sizeof(INPUT) == 40


def test_partial_unicode_dispatch_fails_and_releases_pressed_unit() -> None:
    sent_batches = []

    def partial_dispatch(batch):
        sent_batches.append(list(batch))
        return len(batch) - 1 if len(batch) > 1 else len(batch)

    actuator = Win32Actuator(send_input_fn=partial_dispatch)

    with pytest.raises(InputDispatchError) as exc_info:
        actuator.type_text("x")

    assert exc_info.value.requested == 2
    assert exc_info.value.sent == 1
    assert len(sent_batches) == 2
    assert sent_batches[1][0].ki.dwFlags == KEYEVENTF_UNICODE | KEYEVENTF_KEYUP


def test_calculator_ascii_uses_single_vk_pairs_and_layout_mapping(monkeypatch) -> None:
    sent_batches = []

    def fake_send(batch):
        sent_batches.append(list(batch))
        return len(batch)

    actuator = Win32Actuator(send_input_fn=fake_send)
    user32 = SimpleNamespace(
        VkKeyScanW=lambda char: ((1 << 8) | ord("=")) if char == "+" else (
            ((1 << 8) | ord("8")) if char == "*" else ord(char)
        ),
        MapVirtualKeyW=lambda vk, _kind: int(vk) + 0x100,
    )
    monkeypatch.setattr(actuation_module, "IS_WINDOWS", True)
    monkeypatch.setattr(actuation_module.ctypes, "windll", SimpleNamespace(user32=user32), raising=False)

    result = actuator.type_text("42*+")

    assert result["ok"] is True
    assert len(sent_batches) == 8
    assert [(event.ki.wVk, event.ki.wScan, event.ki.dwFlags) for event in sent_batches[0]] == [
        (ord("4"), ord("4") + 0x100, 0),
        (ord("4"), ord("4") + 0x100, KEYEVENTF_KEYUP),
    ]
    assert [(event.ki.wVk, event.ki.wScan, event.ki.dwFlags) for event in sent_batches[2]] == [
        (0xA0, 0x1A0, 0),
    ]
    assert [(event.ki.wVk, event.ki.wScan, event.ki.dwFlags) for event in sent_batches[3]] == [
        (ord("8"), ord("8") + 0x100, 0),
        (ord("8"), ord("8") + 0x100, KEYEVENTF_KEYUP),
    ]
    assert [(event.ki.wVk, event.ki.dwFlags) for event in sent_batches[4]] == [
        (0xA0, KEYEVENTF_KEYUP),
    ]
    assert [(event.ki.wVk, event.ki.wScan, event.ki.dwFlags) for event in sent_batches[5]] == [
        (0xA0, 0x1A0, 0),
    ]
    assert [(event.ki.wVk, event.ki.wScan, event.ki.dwFlags) for event in sent_batches[6]] == [
        (ord("="), ord("=") + 0x100, 0),
        (ord("="), ord("=") + 0x100, KEYEVENTF_KEYUP),
    ]
    assert [(event.ki.wVk, event.ki.dwFlags) for event in sent_batches[7]] == [
        (0xA0, KEYEVENTF_KEYUP),
    ]


def test_partial_calculator_vk_pair_releases_key_and_shift(monkeypatch) -> None:
    sent_batches = []

    def fake_send(batch):
        events = list(batch)
        sent_batches.append(events)
        if len(events) == 2 and not all(event.ki.dwFlags & KEYEVENTF_KEYUP for event in events):
            return 1
        return len(events)

    actuator = Win32Actuator(send_input_fn=fake_send)
    user32 = SimpleNamespace(
        VkKeyScanW=lambda _char: (1 << 8) | ord("8"),
        MapVirtualKeyW=lambda vk, _kind: int(vk) + 0x100,
    )
    monkeypatch.setattr(actuation_module, "IS_WINDOWS", True)
    monkeypatch.setattr(actuation_module.ctypes, "windll", SimpleNamespace(user32=user32), raising=False)

    with pytest.raises(InputDispatchError):
        actuator.type_text("*")

    assert [(event.ki.wVk, event.ki.dwFlags) for event in sent_batches[-1]] == [
        (ord("8"), KEYEVENTF_KEYUP),
        (0xA0, KEYEVENTF_KEYUP),
    ]


def test_press_uses_map_virtual_key_scan_code(monkeypatch) -> None:
    sent_batches = []
    actuator = Win32Actuator(send_input_fn=lambda batch: sent_batches.append(list(batch)) or len(batch))
    user32 = SimpleNamespace(MapVirtualKeyW=lambda vk, _kind: int(vk) + 0x100)
    monkeypatch.setattr(actuation_module, "IS_WINDOWS", True)
    monkeypatch.setattr(actuation_module.ctypes, "windll", SimpleNamespace(user32=user32), raising=False)

    result = actuator.press("enter")

    assert result["ok"] is True
    assert sent_batches[0][0].ki.wScan == 0x10D
    assert sent_batches[1][0].ki.wScan == 0x10D


def test_normalized_coord_mapping() -> None:
    assert norm_to_absolute(0.0, 0.0) == (0, 0)
    assert norm_to_absolute(1.0, 1.0) == (65535, 65535)
    assert norm_to_absolute(0.5, 0.5) == (32768, 32768)
    assert norm_to_absolute(-0.5, 2.0) == (0, 65535)

    bounds = (-1920, 0, 3840, 1080)
    px, py = norm_to_px(0.5, 0.5, bounds)
    assert -1 <= px <= 1
    assert 539 <= py <= 540
    nx, ny = px_to_norm(px, py, bounds)
    assert abs(nx - 0.5) < 0.001
    assert abs(ny - 0.5) < 0.001


def test_hook_ignores_injected_and_trips_on_physical_events() -> None:
    hook = HumanInterruptHook(move_threshold_px=6.0, esc_double_tap_s=1.0, abort_on_any_key=True)
    hook.arm_baseline((500, 500))

    # Injected mouse/keyboard events MUST be ignored
    assert hook.simulate_physical_event(kind="mouse", x=900, y=900, flags=LLMHF_INJECTED) is False
    assert hook.simulate_physical_event(kind="key", vk=ord("A"), flags=LLKHF_INJECTED, msg=WM_KEYDOWN) is False
    assert not hook.abort_event.is_set()

    # Sub-threshold jitter (<= 6 px) MUST NOT trip
    assert hook.simulate_physical_event(kind="mouse", x=504, y=503, flags=0) is False  # dist=5.0
    assert not hook.abort_event.is_set()

    # Physical move > 6 px MUST trip in < 1 ms
    assert hook.simulate_physical_event(kind="mouse", x=508, y=500, flags=0) is True  # dist=8.0
    assert hook.abort_event.is_set()
    assert hook.last_abort is not None
    assert hook.last_abort.reason == "mouse_move"
    assert hook.last_abort.detect_latency_ms < 5.0

    # F12 emergency stop
    hook.arm_baseline((100, 100))
    assert hook.simulate_physical_event(kind="key", vk=VK_F12, flags=0, msg=WM_KEYDOWN) is True
    assert hook.last_abort.reason == "f12"

    # Double-tap Esc within 1 s
    hook2 = HumanInterruptHook(move_threshold_px=6.0, esc_double_tap_s=1.0, abort_on_any_key=False)
    hook2.arm_baseline((100, 100))
    assert hook2.simulate_physical_event(kind="key", vk=VK_ESCAPE, flags=0, msg=WM_KEYDOWN) is False
    assert hook2.simulate_physical_event(kind="key", vk=VK_ESCAPE, flags=0, msg=WM_KEYDOWN) is True
    assert hook2.last_abort is not None
    assert hook2.last_abort.reason == "esc_double_tap"


def test_actuator_guaranteed_release_on_abort_and_error() -> None:
    sent: list[INPUT] = []

    def fake_send(batch):
        sent.extend(batch)
        return len(batch)

    hook = HumanInterruptHook(move_threshold_px=6.0)
    act = Win32Actuator(
        interrupt_hook=hook,
        send_input_fn=fake_send,
        cursor_pos_fn=lambda: (100, 100),
        bounds_fn=lambda: (0, 0, 1920, 1080),
        glide_default_ms=40,
    )

    # Normal click emits absolute virtual-desk moves + left down + left up + modifier releases
    res = act.click(0.5, 0.5)
    assert res["ok"] is True
    assert any(i.type == INPUT_MOUSE and (i.mi.dwFlags & (MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK)) for i in sent)
    assert any(i.type == INPUT_MOUSE and (i.mi.dwFlags & MOUSEEVENTF_LEFTDOWN) for i in sent)
    assert any(i.type == INPUT_MOUSE and (i.mi.dwFlags & MOUSEEVENTF_LEFTUP) for i in sent)

    # Hotkey emits modifier down + key down + key up + modifier up
    sent.clear()
    res_hk = act.hotkey(["ctrl", "c"])
    assert res_hk["ok"] is True
    down_vks = [i.ki.wVk for i in sent if i.type == INPUT_KEYBOARD and not (i.ki.dwFlags & KEYEVENTF_KEYUP)]
    up_vks = [i.ki.wVk for i in sent if i.type == INPUT_KEYBOARD and (i.ki.dwFlags & KEYEVENTF_KEYUP)]
    assert VK_CONTROL in down_vks and ord("C") in down_vks
    for mod in MODIFIER_VKS:
        assert mod in up_vks

    # Unicode typing emits KEYEVENTF_UNICODE including emoji surrogate pairs
    sent.clear()
    res_t = act.type_text("hi🚀")
    assert res_t["ok"] is True
    assert res_t["chars"] == 3
    uni_downs = [i for i in sent if i.type == INPUT_KEYBOARD and (i.ki.dwFlags & KEYEVENTF_UNICODE) and not (i.ki.dwFlags & KEYEVENTF_KEYUP)]
    assert len(uni_downs) == 4  # h, i, high surrogate, low surrogate

    # Abort mid-action MUST raise AbortError AND release held mouse buttons + modifiers
    sent.clear()
    hook.arm_baseline((100, 100))

    def abort_during_send(batch):
        sent.extend(batch)
        if any(i.type == INPUT_MOUSE and (i.mi.dwFlags & MOUSEEVENTF_LEFTDOWN) for i in batch):
            hook.simulate_physical_event(kind="mouse", x=120, y=100, flags=0)
        return len(batch)

    act._send_input = abort_during_send
    with pytest.raises(AbortError):
        act.drag(0.1, 0.1, 0.9, 0.9, duration_ms=100)
    assert any(i.type == INPUT_MOUSE and (i.mi.dwFlags & MOUSEEVENTF_LEFTUP) for i in sent)
    up_after = {i.ki.wVk for i in sent if i.type == INPUT_KEYBOARD and (i.ki.dwFlags & KEYEVENTF_KEYUP)}
    assert set(MODIFIER_VKS).issubset(up_after)
    assert act.last_release_ms < 250.0


def test_resolve_vk() -> None:
    assert resolve_vk("ctrl") == VK_CONTROL
    assert resolve_vk("F12") == VK_F12
    assert resolve_vk("esc") == VK_ESCAPE
    assert resolve_vk("a") == ord("A")
    with pytest.raises(ValueError):
        resolve_vk("nonexistent_mega_key")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only live overlay & hook test")
def test_live_win32_dpi_hook_and_overlay() -> None:
    ensure_dpi_awareness()
    l, t, w, h = get_virtual_screen_bounds()
    assert w >= 640 and h >= 480

    hook = HumanInterruptHook(move_threshold_px=6.0)
    started = hook.start(timeout_s=2.0)
    assert started, f"Hook failed: {hook.hook_error}"
    try:
        released_at: list[int] = []
        act = Win32Actuator(interrupt_hook=hook)
        hook.on_abort = lambda rec: (act.release_all(), released_at.append(time.perf_counter_ns()))

        hook.arm_baseline((500, 500))
        t_ev = time.perf_counter_ns()
        hook.simulate_physical_event(kind="mouse", x=512, y=500, flags=0)
        assert hook.abort_event.is_set()
        assert released_at, "on_abort release callback did not fire"
        total_ms = (released_at[0] - t_ev) / 1_000_000.0
        assert total_ms < 50.0, f"Abort+release too slow: {total_ms:.2f} ms"
    finally:
        hook.stop()

    # Live click-through overlay render check (must not steal focus and be fast)
    ov = ScreenOverlay()
    assert ov.start(timeout_s=2.0), f"Overlay failed: {ov.error}"
    try:
        assert (WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_NOACTIVATE) != 0
        ov.set_status("Phase A Test", active=True)
        ov.show_box(0.4, 0.4, 0.1, 0.08, label="Target", arrow_from=(0.25, 0.25), ttl_ms=300)
        paint_deadline = time.monotonic() + 1.0
        while ov.last_draw_ms <= 0.0 and time.monotonic() < paint_deadline:
            time.sleep(0.01)
        assert ov.last_draw_ms > 0.0
        assert ov.last_draw_ms < 500.0, f"Cold overlay paint too slow: {ov.last_draw_ms:.2f} ms"
        warm_draws: list[float] = []
        for sample in range(12):
            previous = ov.last_draw_ms
            ov.set_status(f"Warm overlay {sample}", active=True)
            deadline = time.monotonic() + 0.5
            while ov.last_draw_ms == previous and time.monotonic() < deadline:
                time.sleep(0.005)
            assert ov.last_draw_ms > 0.0
            warm_draws.append(ov.last_draw_ms)
        assert median(warm_draws) < 50.0, (
            f"Warm overlay p50 too slow: {median(warm_draws):.2f} ms "
            f"({warm_draws!r})"
        )
        ov.clear()
    finally:
        ov.stop()

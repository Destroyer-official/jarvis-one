"""Phase F tests: background app targeting (no focus steal) & stale-screen preflight gate."""

from __future__ import annotations

import subprocess
import sys
import time

import pytest

from jarvis_one.desktop.background_driver import find_app_window, list_apps
from jarvis_one.desktop.preflight import PreflightGate
from jarvis_one.desktop.stream_executor import HyperdriveStreamExecutor
from jarvis_one.desktop.uia_delta import UIADeltaTracker
from jarvis_one.desktop.win32_actuation import get_cursor_pos


def test_preflight_blocks_drift_closed_hwnd_busy_and_loading_dom() -> None:
    gate = PreflightGate(max_drift_px=12.0, max_busy_frames=2, max_layout_shift=0.05)

    # Stable target passes in <15 ms
    ok_res = gate.check_desktop_target(
        hwnd=100,
        expected_rect_px=(100, 100, 200, 150),
        current_rect_px=(104, 102, 204, 152),
        busy_frames=1,
        is_window_fn=lambda _h: True,
    )
    assert ok_res.ok is True and ok_res.stale is False
    assert ok_res.latency_ms < 15.0

    # Shifted >12 px fails preflight (0 blind misclicks!)
    drift_res = gate.check_desktop_target(
        hwnd=100,
        expected_rect_px=(100, 100, 200, 150),
        current_rect_px=(130, 100, 230, 150),
        is_window_fn=lambda _h: True,
    )
    assert drift_res.ok is False and drift_res.stale is True
    assert "target_bbox_drift" in drift_res.reason

    # Busy DXGI frames >2 fails preflight
    busy_res = gate.check_desktop_target(hwnd=100, busy_frames=4, is_window_fn=lambda _h: True)
    assert busy_res.ok is False and "region_unsettled" in busy_res.reason

    # Closed HWND fails preflight
    dead_res = gate.check_desktop_target(hwnd=100, is_window_fn=lambda _h: False)
    assert dead_res.ok is False and "target_hwnd_closed" in dead_res.reason

    # Browser readiness & layout shift
    assert gate.check_browser_ready({"readyState": "loading", "layoutShift": 0.0}).ok is False
    assert gate.check_browser_ready({"readyState": "complete", "layoutShift": 0.12}).ok is False
    assert gate.check_browser_ready({"readyState": "complete", "layoutShift": 0.01}).ok is True


def test_executor_refuses_blind_click_on_stale_target() -> None:
    sent = []
    from jarvis_one.desktop.win32_actuation import Win32Actuator

    act = Win32Actuator(send_input_fn=lambda b: (sent.extend(b), len(b))[1])
    ex = HyperdriveStreamExecutor(actuator=act)
    res, _ = ex.execute_action(
        {
            "op": "click",
            "x": 0.5,
            "y": 0.5,
            "expected_rect_px": [100, 100, 200, 140],
            "current_rect_px": [150, 150, 250, 190],
        }
    )
    assert res["ok"] is False and res.get("stale") is True
    assert sent == [], "Stale target must NEVER emit a blind click!"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only live background targeting test")
def test_live_list_apps_and_background_win32_edit_no_focus_steal() -> None:
    import ctypes
    import win32api
    import win32con
    import win32gui

    apps = list_apps()
    assert len(apps) >= 1
    assert all(isinstance(a.hwnd, int) and a.desktop_id for a in apps)

    # Create a background native Win32 test window with an Edit child so we NEVER disturb the user!
    class_name = "JarvisBgTestWnd"
    hinst = win32api.GetModuleHandle(None)
    wc = win32gui.WNDCLASS()
    wc.lpszClassName = class_name
    wc.hInstance = hinst
    wc.lpfnWndProc = lambda h, m, w, l: win32gui.DefWindowProc(h, m, w, l)
    atom = win32gui.RegisterClass(wc)
    hwnd = win32gui.CreateWindowEx(0, class_name, "JARVIS BG Target", win32con.WS_OVERLAPPEDWINDOW, 50, 50, 400, 200, 0, 0, hinst, None)
    edit_hwnd = win32gui.CreateWindowEx(0, "Edit", "initial", win32con.WS_CHILD | win32con.WS_VISIBLE, 10, 10, 360, 120, hwnd, 0, hinst, None)
    try:
        fg_before = int(win32gui.GetForegroundWindow() or 0)

        tracker = UIADeltaTracker()
        snap = tracker.snapshot_foreground(hwnd=hwnd, raise_window=False, title_override="JARVIS BG Target", process_override="python.exe")
        res = tracker.set_value("hello from background driver", hwnd=hwnd, raise_window=False)

        fg_after = int(win32gui.GetForegroundWindow() or 0)
        buf = ctypes.create_unicode_buffer(256)
        ctypes.windll.user32.GetWindowTextW(edit_hwnd, buf, 256)

        assert res["ok"] is True
        assert res["raised"] is False
        assert res["cursor_moved"] is False
        assert res["pattern"] in ("ValuePattern", "WM_SETTEXT")
        assert buf.value == "hello from background driver"
        assert fg_after != hwnd, "Background write stole foreground focus to target window!"
        assert snap.hwnd == hwnd
    finally:
        win32gui.DestroyWindow(hwnd)
        win32gui.UnregisterClass(atom, hinst)

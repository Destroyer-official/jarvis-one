"""Safe-mode coverage for the Windows desktop controller.

These tests never move the mouse, type, launch or terminate anything: safe mode
short-circuits every input path before it reaches pyautogui/pywin32.
"""

from __future__ import annotations

import os
import sys

import pytest

if sys.platform != "win32" and not os.environ.get("DISPLAY"):
    pytest.skip("headless environment without DISPLAY", allow_module_level=True)

from jarvis_one.skills.desktop_control import DesktopControlModule, WindowInfo


@pytest.fixture()
def controller():
    return DesktopControlModule(safe_mode=True)


def test_safe_mode_reports_itself(controller):
    status = controller.get_status()
    assert status["safe_mode"] is True
    assert "pyautogui_available" in status


def test_keyboard_and_mouse_inputs_are_simulated(controller):
    assert controller.move_mouse(10, 10) is True
    assert controller.click(10, 10) is True
    assert controller.drag(0, 0, 10, 10) is True
    assert controller.scroll(1) is True
    assert controller.type_text("hello") is True
    assert controller.press_key("enter") is True
    assert controller.hotkey("ctrl", "c") is True


def test_application_actions_are_simulated(controller):
    assert controller.launch_application("notepad.exe") is True
    assert controller.terminate_process("definitely-not-running.exe") is True


def test_window_actions_are_simulated(controller):
    window = WindowInfo(
        hwnd=1,
        title="Notepad",
        class_name="Notepad",
        pid=1,
        is_visible=True,
        is_minimized=False,
        is_maximized=False,
        rect=(0, 0, 100, 100),
    )
    assert controller.focus_window(window) is True
    assert controller.minimize_window(window) is True
    assert controller.maximize_window(window) is True
    assert controller.restore_window(window) is True
    assert controller.close_window(window) is True
    assert controller.move_window(window, 10, 10) is True
    assert controller.resize_window(window, 200, 200) is True

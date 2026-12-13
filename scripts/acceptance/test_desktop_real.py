"""
Real desktop-input acceptance test (Windows only, explicit opt-in).

This is the "real keypress" counterpart to the unit tests. It launches
Notepad through the automation plugin, focuses that exact window, types a
unique marker, copies the text back through the clipboard, and closes only
the window it created.

Safety:
  * does nothing unless JARVIS_ACCEPT_REAL_INPUT=1;
  * enables the plugin with safe_mode=false only for this process;
  * verifies its own Notepad window is foreground before typing;
  * never terminates an unrelated Notepad session.

Run:
    $env:JARVIS_ACCEPT_REAL_INPUT='1'
    artifacts\\venv\\Scripts\\python.exe scripts\\acceptance\\test_desktop_real.py
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

OPT_IN = "JARVIS_ACCEPT_REAL_INPUT"
MARKER_PREFIX = "JARVIS_ACCEPT_"


def _notepad_pids() -> set[int]:
    import psutil

    found: set[int] = set()
    for process in psutil.process_iter(["name"]):
        name = (process.info.get("name") or "").lower()
        if name in {"notepad.exe", "notepad"}:
            found.add(process.pid)
    return found


def _visible_windows_for(pid: int) -> list[int]:
    import win32gui
    import win32process

    windows: list[int] = []

    def callback(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return True
        _, window_pid = win32process.GetWindowThreadProcessId(hwnd)
        if window_pid == pid and win32gui.GetWindowText(hwnd):
            windows.append(hwnd)
        return True

    win32gui.EnumWindows(callback, None)
    return windows


def _notepad_windows(pids: set[int] | None = None) -> set[int]:
    pids = pids if pids is not None else _notepad_pids()
    found: set[int] = set()
    for pid in pids:
        found.update(_visible_windows_for(pid))
    return found


def _wait_for_new_window(before: set[int], timeout: float = 10.0) -> int | None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        new = _notepad_windows() - before
        if new:
            return sorted(new)[0]
        time.sleep(0.25)
    return None


def _read_clipboard() -> str:
    import win32clipboard

    win32clipboard.OpenClipboard()
    try:
        if not win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_UNICODETEXT):
            return ""
        return win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT)
    finally:
        win32clipboard.CloseClipboard()


def _clear_clipboard() -> None:
    import win32clipboard

    win32clipboard.OpenClipboard()
    try:
        win32clipboard.EmptyClipboard()
    finally:
        win32clipboard.CloseClipboard()


def _foreground_is(hwnd: int) -> bool:
    import win32gui

    return win32gui.GetForegroundWindow() == hwnd


def _close_our_window(controller, hwnd: int, pid: int) -> None:
    """Close the acceptance window, discarding the marker only."""
    import win32gui

    # Undo the typed marker first; Notepad usually clears its modified flag.
    controller.hotkey("ctrl", "z")
    time.sleep(0.3)

    win32gui.PostMessage(hwnd, 0x0010, 0, 0)  # WM_CLOSE
    time.sleep(0.8)

    # A save prompt may still appear (localized). Try the "Don't save" mnemonic.
    foreground = win32gui.GetForegroundWindow()
    if foreground != hwnd:
        class_name = win32gui.GetClassName(foreground)
        if class_name == "#32770":
            controller.hotkey("alt", "n")
            time.sleep(0.4)
            if win32gui.GetForegroundWindow() == foreground:
                controller.press_key("esc")

    if win32gui.IsWindow(hwnd):
        print(
            "NOTE: the acceptance Notepad window is still open; close it manually "
            "(no process was terminated to avoid affecting other windows)"
        )


async def run() -> int:
    if os.environ.get(OPT_IN) != "1":  # noqa: PLR1714
        print(f"SKIP: set {OPT_IN}=1 to allow real keyboard/mouse input")
        return 0
    if sys.platform != "win32":
        print(f"SKIP: real desktop acceptance requires Windows (platform={sys.platform})")
        return 0

    try:
        import psutil  # noqa: F401
        import win32gui  # noqa: F401
        import win32process  # noqa: F401
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL: pywin32/psutil unavailable: {exc}")
        return 1

    from jarvis_one.platform.events import EventBus
    from jarvis_one.platform.plugin import PluginContext
    from jarvis_one.plugins.automation_desktop.plugin import DesktopAutomationPlugin

    plugin = DesktopAutomationPlugin()
    await plugin.setup(
        PluginContext(
            settings={
                "automation_desktop": {
                    "enabled": True,
                    "safe_mode": False,
                    "require_approval": True,
                    "max_steps": 10,
                    "screenshot_each_step": False,
                }
            },
            events=EventBus(),
        )
    )

    controller = plugin._get_controller()
    if controller is None or getattr(controller, "safe_mode", True):
        print(f"FAIL: real controller unavailable ({plugin._controller_error})")
        return 1

    before = _notepad_pids()
    before_windows = _notepad_windows(before)
    armed = await plugin._tool_arm(approved=True)
    if not armed.get("armed"):
        print(f"FAIL: arm rejected: {armed}")
        return 1

    launched = await plugin._tool_act("launch", {"path": "notepad.exe"}, approved=True)
    if not launched.get("ok"):
        print(f"FAIL: launch failed: {launched}")
        await plugin._tool_disarm()
        return 1

    try:
        hwnd = _wait_for_new_window(before_windows)
        if hwnd is None:
            print("FAIL: no new Notepad window appeared; refusing to touch existing windows")
            return 1

        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        title = win32gui.GetWindowText(hwnd)
        print(f"INFO: launched window {hwnd} pid={pid} title={title!r}")
        window = controller.find_window(title=title)
        if window is None:
            print(f"FAIL: controller could not find window titled {title!r}")
            return 1

        if not controller.focus_window(window):
            print("FAIL: focus_window returned false")
            return 1

        deadline = time.time() + 4
        while time.time() < deadline and not _foreground_is(hwnd):
            controller.focus_window(window)
            time.sleep(0.3)
        if not _foreground_is(hwnd):
            print("FAIL: refusing to type because our window is not foreground")
            return 1

        marker = MARKER_PREFIX + uuid.uuid4().hex[:8]
        typed = await plugin._tool_act("type", {"text": marker}, approved=True)
        if not typed.get("ok"):
            print(f"FAIL: type failed: {typed}")
            return 1

        time.sleep(0.4)
        _clear_clipboard()
        controller.hotkey("ctrl", "a")
        controller.hotkey("ctrl", "c")
        time.sleep(0.5)
        captured = _read_clipboard()
        if marker not in captured:
            print(f"FAIL: clipboard did not contain the marker ({captured[:80]!r})")
            return 1

        print(f"PASS: typed and read back {len(marker)} characters in Notepad")
        print(f"PASS: window {hwnd} title={title!r} pid={pid}")
        print("PASS: plugin armed, executed, and will now disarm")
        return 0
    finally:
        try:
            if "hwnd" in locals() and "pid" in locals():
                _close_our_window(controller, hwnd, pid)
        finally:
            disarmed = await plugin._tool_disarm()
            print(f"PASS: disarmed={not disarmed.get('armed', False)}")


def main() -> int:
    return asyncio.run(run())


if __name__ == "__main__":
    raise SystemExit(main())

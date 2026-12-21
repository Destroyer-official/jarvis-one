"""Unit tests for the bounded desktop automation plugin."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.registry import PluginRegistry
from jarvis_one.plugins.automation_desktop.plugin import DesktopAutomationPlugin
from jarvis_one.skills.desktop_control import WindowInfo


def make_context(**settings) -> PluginContext:
    return PluginContext(settings=settings, events=EventBus())


class FakeImage:
    size = (320, 200)


class FakeController:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple, dict]] = []

    def _record(self, name, *args, **kwargs):
        self.calls.append((name, args, kwargs))

    def get_status(self):
        return {"safe_mode": True, "screen_width": 1920, "screen_height": 1080}

    def move_mouse(self, x, y, duration=0.0):
        self._record("move_mouse", x, y, duration=duration)
        return True

    def click(self, x=None, y=None, button="left", clicks=1, interval=0.0):
        self._record("click", x, y, button=button, clicks=clicks)
        return True

    def drag(self, *args, **kwargs):
        self._record("drag", *args, **kwargs)
        return True

    def scroll(self, clicks, x=None, y=None):
        self._record("scroll", clicks, x, y)
        return True

    def type_text(self, text, interval=0.0):
        self._record("type_text", text, interval=interval)
        return True

    def press_key(self, key, presses=1, interval=0.0):
        self._record("press_key", key, presses=presses)
        return True

    def hotkey(self, *keys):
        self._record("hotkey", *keys)
        return True

    def launch_application(self, path, args=None):
        self._record("launch_application", path, args)
        return True

    def terminate_process(self, process, force=True):
        self._record("terminate_process", process, force=force)
        return True

    def find_window(self, title=None, class_name=None):
        return WindowInfo(1, title or "win", "class", 10, True, False, False, (0, 0, 10, 10))

    def focus_window(self, window):
        self._record("focus_window", window.title)
        return True

    def minimize_window(self, window):
        return True

    def maximize_window(self, window):
        return True

    def close_window(self, window):
        return True

    def get_all_windows(self):
        return [
            WindowInfo(1, "Notepad", "Notepad", 10, True, False, False, (0, 0, 400, 300)),
            WindowInfo(2, "Browser", "Chrome", 11, True, False, False, (0, 0, 800, 600)),
        ]

    def take_screenshot(self, region=None, save_path=None):
        self._record("take_screenshot", region, save_path=save_path)
        if save_path:
            Path(save_path).write_bytes(b"fake-png")
        return FakeImage()


def make_plugin(tmp_path: Path, **overrides) -> tuple[DesktopAutomationPlugin, FakeController]:
    plugin = DesktopAutomationPlugin()
    settings = {
        "automation_desktop": {
            "enabled": True,
            "safe_mode": True,
            "require_approval": True,
            "max_steps": 20,
            "max_plan_steps": 20,
            "screenshot_dir": str(tmp_path / "screens"),
            "audit_log": str(tmp_path / "automation.jsonl"),
            "screenshot_each_step": True,
            **overrides,
        }
    }
    asyncio.run(plugin.setup(make_context(**settings)))
    controller = FakeController()
    plugin.controller_factory = lambda: controller
    return plugin, controller


# ── registration ────────────────────────────────────────────────────────────

def test_plugin_is_discovered():
    reg = PluginRegistry(make_context())
    discovered = reg.discover()
    assert "automation_desktop" in discovered
    assert isinstance(reg.plugins["automation_desktop"], DesktopAutomationPlugin)


def test_tools_are_declared(tmp_path):
    plugin, _ = make_plugin(tmp_path)
    assert {spec.name for spec in plugin.tools()} == {
        "automation.status",
        "automation.arm",
        "automation.disarm",
        "automation.screenshot",
        "automation.act",
        "automation.run_plan",
        "automation.list_windows",
        "automation.ui_tree",
        "automation.ui_action",
        "automation.ui_batch",
    }
    act = next(spec for spec in plugin.tools() if spec.name == "automation.act")
    assert act.safety == "dangerous"


# ── arm / approval / kill switch ────────────────────────────────────────────

def test_disabled_plugin_blocks_arm(tmp_path):
    plugin, _ = make_plugin(tmp_path, enabled=False)
    result = asyncio.run(plugin._tool_arm(approved=True))
    assert result["armed"] is False
    assert result["decision"] == "disabled"


def test_arm_requires_approval_and_resets_steps(tmp_path):
    plugin, _ = make_plugin(tmp_path)
    denied = asyncio.run(plugin._tool_arm())
    assert denied["decision"] == "approval_required"

    plugin.steps = 5
    armed = asyncio.run(plugin._tool_arm(approved=True, max_steps=3))
    assert armed["armed"] is True
    assert armed["max_steps"] == 3
    assert armed["steps"] == 0


def test_act_requires_armed_and_approval(tmp_path):
    plugin, controller = make_plugin(tmp_path)
    not_armed = asyncio.run(plugin._tool_act("type", {"text": "hi"}, approved=True))
    assert not_armed["decision"] == "not_armed"
    assert controller.calls == []

    asyncio.run(plugin._tool_arm(approved=True))
    no_approval = asyncio.run(plugin._tool_act("type", {"text": "hi"}))
    assert no_approval["decision"] == "approval_required"
    assert controller.calls == []

    executed = asyncio.run(plugin._tool_act("type", {"text": "hi"}, approved=True))
    assert executed["decision"] == "executed"
    assert executed["ok"] is True
    assert executed["safe_mode"] is True
    assert controller.calls[0][0] == "type_text"


def test_disarm_is_a_kill_switch(tmp_path):
    plugin, controller = make_plugin(tmp_path)
    asyncio.run(plugin._tool_arm(approved=True))
    asyncio.run(plugin._tool_disarm())

    blocked = asyncio.run(plugin._tool_act("click", {"x": 1, "y": 2}, approved=True))
    assert blocked["decision"] == "not_armed"
    assert controller.calls == []


def test_step_limit_is_enforced(tmp_path):
    plugin, controller = make_plugin(tmp_path)
    asyncio.run(plugin._tool_arm(approved=True, max_steps=2))

    first = asyncio.run(plugin._tool_act("click", {"x": 1, "y": 2}, approved=True))
    second = asyncio.run(plugin._tool_act("click", {"x": 1, "y": 2}, approved=True))
    third = asyncio.run(plugin._tool_act("click", {"x": 1, "y": 2}, approved=True))

    assert first["ok"] and second["ok"]
    assert third["decision"] == "step_limit"
    assert len(controller.calls) == 2


# ── actions ─────────────────────────────────────────────────────────────────

def test_actions_dispatch_to_controller(tmp_path):
    plugin, controller = make_plugin(tmp_path)
    asyncio.run(plugin._tool_arm(approved=True))

    launched = asyncio.run(
        plugin._tool_act(
            "launch",
            {"path": "notepad.exe"},
            approved=True,
        )
    )
    assert launched["ok"] is True
    assert controller.calls[-1][0] == "launch_application"

    focused = asyncio.run(
        plugin._tool_act("focus_window", {"title": "Notepad"}, approved=True)
    )
    assert focused["ok"] is True
    assert controller.calls[-1][0] == "focus_window"


def test_unsupported_action_is_rejected(tmp_path):
    plugin, _ = make_plugin(tmp_path)
    asyncio.run(plugin._tool_arm(approved=True))
    result = asyncio.run(plugin._tool_act("format_disk", {}, approved=True))
    assert result["allowed"] is True
    assert result["ok"] is False
    assert "unsupported" in result["error"]


def test_screenshot_requires_approval(tmp_path):
    plugin, controller = make_plugin(tmp_path)
    denied = asyncio.run(plugin._tool_screenshot())
    assert denied["decision"] == "approval_required"

    captured = asyncio.run(plugin._tool_screenshot(approved=True))
    assert captured["available"] is True
    assert captured["ok"] is True
    assert Path(captured["path"]).exists()
    assert controller.calls[-1][0] == "take_screenshot"


def test_list_windows_serializes(tmp_path):
    plugin, _ = make_plugin(tmp_path)
    result = asyncio.run(plugin._tool_list_windows())
    assert result["available"] is True
    assert result["count"] == 2
    assert result["windows"][0]["title"] == "Notepad"


# ── run_plan ────────────────────────────────────────────────────────────────

def test_run_plan_executes_and_caps_steps(tmp_path):
    plugin, controller = make_plugin(tmp_path, max_plan_steps=2)
    asyncio.run(plugin._tool_arm(approved=True))

    result = asyncio.run(
        plugin._tool_run_plan(
            steps=[
                {"action": "type", "parameters": {"text": "hello"}},
                {"action": "key", "parameters": {"key": "enter"}},
                {"action": "type", "parameters": {"text": "ignored"}},
            ],
            approved=True,
        )
    )
    assert result["steps_used"] == 2
    assert result["stopped_reason"] == "step_limit"
    assert len(result["screenshots"]) == 2
    assert len(controller.calls) >= 4  # 2 actions + 2 screenshots


def test_run_plan_requires_arm(tmp_path):
    plugin, _ = make_plugin(tmp_path)
    result = asyncio.run(plugin._tool_run_plan(steps=[{"action": "type", "parameters": {"text": "x"}}], approved=True))
    assert result["decision"] == "not_armed"


def test_run_plan_stops_on_failure(tmp_path):
    plugin, _ = make_plugin(tmp_path)
    asyncio.run(plugin._tool_arm(approved=True))

    class FailingController(FakeController):
        def click(self, x=None, y=None, **kwargs):
            return False

    controller = FailingController()
    plugin.controller_factory = lambda: controller

    result = asyncio.run(
        plugin._tool_run_plan(
            steps=[
                {"action": "click", "parameters": {"x": 1, "y": 2}},
                {"action": "type", "parameters": {"text": "never"}},
            ],
            approved=True,
            screenshot_each_step=False,
        )
    )
    assert result["stopped_reason"] == "step_failed"
    assert result["steps_used"] == 1


# ── audit ───────────────────────────────────────────────────────────────────

def test_audit_does_not_store_typed_text(tmp_path):
    plugin, _ = make_plugin(tmp_path)
    asyncio.run(plugin._tool_arm(approved=True))
    asyncio.run(plugin._tool_act("type", {"text": "super-secret-password"}, approved=True))

    text = (tmp_path / "automation.jsonl").read_text(encoding="utf-8")
    assert "super-secret-password" not in text
    assert "[21 chars]" in text

    record = json.loads(text.strip().splitlines()[-1])
    assert record["source"] == "automation_desktop"
    assert record["tool"] == "automation.type"

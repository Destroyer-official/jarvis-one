"""Unit tests for monitor + watcher plugins (fake info/observer)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.plugins.system_monitor.plugin import (
    SystemMonitorPlugin,
    extract_sample,
    find_breaches,
)
from jarvis_one.plugins.system_watcher.plugin import SystemWatcherPlugin


def test_extract_sample_and_breaches():
    info = {
        "cpu": {"percent": 97.5},
        "memory": {"percent": 40.0},
        "disk": {"percent": 99.0},
        "uptime_seconds": 100,
        "battery": {"percent": 55},
    }
    sample = extract_sample(info)
    assert sample["cpu_percent"] == 97.5
    breaches = find_breaches(sample, {"cpu_percent": 90, "memory_percent": 90, "disk_percent": 95})
    assert {b["metric"] for b in breaches} == {"cpu_percent", "disk_percent"}


def _monitor_ctx(tmp_path):
    return PluginContext(
        settings={
            "system_monitor": {
                "enabled": False,
                "poll_seconds": 60,
                "notify_on_breach": True,
                "notify_cooldown_seconds": 3600,
            }
        },
        events=EventBus(),
    )


def test_monitor_sample_breach_notify_and_cooldown(tmp_path):
    plugin = SystemMonitorPlugin()
    asyncio.run(plugin.setup(_monitor_ctx(tmp_path)))
    plugin.info_fn = lambda: {"cpu": {"percent": 99.0}, "memory": {"percent": 10.0}, "disk": {"percent": 10.0}}
    notifications: list[tuple] = []
    plugin.notify_fn = lambda title, message: notifications.append((title, message))

    sample = asyncio.run(plugin._sample_once())
    assert sample["breaches"]
    assert len(notifications) == 1

    asyncio.run(plugin._sample_once())
    assert len(notifications) == 1  # cooldown suppresses the repeat

    status = asyncio.run(plugin._tool_status())
    assert status["enabled"] is False
    assert status["running"] is False
    assert status["samples"] == 2

    history = asyncio.run(plugin._tool_history(limit=1))
    assert len(history["samples"]) == 1


class FakeObserver:
    def __init__(self):
        self.scheduled: list[tuple] = []
        self.handler = None
        self.started = False
        self.stopped = False

    def schedule(self, handler, path, recursive=False):
        self.handler = handler
        self.scheduled.append((path, recursive))

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def join(self, timeout=None):
        return None


def _watcher_ctx(tmp_path):
    return PluginContext(
        settings={
            "system_watcher": {
                "enabled": False,
                "require_approval": True,
                "paths": [str(tmp_path)],
                "notify_on_event": True,
                "debounce_seconds": 3600,
            }
        },
        events=EventBus(),
    )


def test_watcher_start_record_debounce_stop(tmp_path, monkeypatch):
    pytest.importorskip("watchdog")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    plugin = SystemWatcherPlugin()
    asyncio.run(plugin.setup(_watcher_ctx(tmp_path)))
    fake = FakeObserver()
    plugin.observer_factory = lambda: fake
    notifications: list[tuple] = []
    plugin.notify_fn = lambda title, message: notifications.append((title, message))

    denied = asyncio.run(plugin._tool_start(approved=False))
    assert denied["allowed"] is False
    assert fake.started is False

    started = asyncio.run(plugin._tool_start(approved=True))
    assert started["ok"] is True
    assert fake.started is True
    assert fake.scheduled and fake.scheduled[0][1] is False

    event = SimpleNamespace(src_path=str(tmp_path / "note.txt"), dest_path="", is_directory=False)
    fake.handler.on_created(event)
    fake.handler.on_created(event)  # debounced duplicate
    assert plugin.events_seen == 2
    assert len(notifications) == 1

    deleted = SimpleNamespace(src_path=str(tmp_path / "old.txt"), dest_path="", is_directory=False)
    fake.handler.on_deleted(deleted)
    assert plugin.events_seen == 3
    assert len(notifications) == 2

    status = asyncio.run(plugin._tool_status())
    assert status["running"] is True
    assert status["events_seen"] == 3

    stopped = asyncio.run(plugin._tool_stop(approved=True))
    assert stopped["ok"] is True
    assert fake.stopped is True


def test_watcher_respects_disabled_event_kinds(tmp_path, monkeypatch):
    pytest.importorskip("watchdog")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    ctx = _watcher_ctx(tmp_path)
    ctx.settings["system_watcher"]["notify_on_event"] = False
    ctx.settings["system_watcher"]["events"] = {"created": False}
    plugin = SystemWatcherPlugin()
    asyncio.run(plugin.setup(ctx))
    fake = FakeObserver()
    plugin.observer_factory = lambda: fake
    asyncio.run(plugin._tool_start(approved=True))
    fake.handler.on_created(SimpleNamespace(src_path=str(tmp_path / "x.txt"), dest_path="", is_directory=False))
    fake.handler.on_deleted(SimpleNamespace(src_path=str(tmp_path / "x.txt"), dest_path="", is_directory=False))
    assert plugin.events_seen == 1  # only the delete was recorded
    asyncio.run(plugin._tool_stop(approved=True))

"""Unit tests for the system_scheduler plugin (fake tool runner)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.plugins.system_scheduler.plugin import (
    SystemSchedulerPlugin,
    compute_next_run,
    validate_schedule,
)


def _ctx(tmp_path, tool_runner=None, tool_resolver=None, enabled=True, poll=60):
    ctx = PluginContext(
        settings={
            "system_scheduler": {
                "enabled": enabled,
                "require_approval": True,
                "file": str(tmp_path / "schedules.json"),
                "audit_log": str(tmp_path / "logs" / "scheduler_audit.jsonl"),
                "poll_seconds": poll,
                "max_jobs": 50,
            }
        },
        events=EventBus(),
    )
    ctx.tool_runner = tool_runner
    ctx.tool_resolver = tool_resolver
    return ctx


def _safe_resolver():
    async def resolver(name):
        if name == "system.shell":
            return SimpleNamespace(safety="dangerous")
        if name == "system.info":
            return SimpleNamespace(safety="safe")
        return None

    return resolver


# ── pure schedule math ──────────────────────────────────────────────────────

def test_validate_interval_bounds():
    ok, err = validate_schedule({"kind": "interval", "seconds": 120})
    assert err == "" and ok["seconds"] == 120
    bad, err = validate_schedule({"kind": "interval", "seconds": 5})
    assert bad is None and "60" in err


def test_validate_daily_and_once():
    ok, _ = validate_schedule({"kind": "daily", "time": "09:30"})
    assert ok == {"kind": "daily", "time": "09:30"}
    bad, _ = validate_schedule({"kind": "daily", "time": "25:00"})
    assert bad is None
    past, err = validate_schedule({"kind": "once", "at": "2000-01-01T00:00:00+00:00"})
    assert past is None and "future" in err


def test_compute_next_run_daily():
    after = datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc)
    assert compute_next_run({"kind": "daily", "time": "11:00"}, after=after).startswith("2026-01-01T11:00")
    assert compute_next_run({"kind": "daily", "time": "09:30"}, after=after).startswith("2026-01-02T09:30")


def test_compute_next_run_interval_anchors_on_last_run():
    after = datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc)
    nxt = compute_next_run(
        {"kind": "interval", "seconds": 120},
        after=after,
        last_run_at="2026-01-01T10:00:00+00:00",
    )
    assert nxt.startswith("2026-01-01T10:02")


def test_compute_next_run_once_expires():
    after = datetime(2026, 1, 2, tzinfo=timezone.utc)
    assert compute_next_run({"kind": "once", "at": "2026-01-01T00:00:00+00:00"}, after=after) is None


# ── plugin behaviour (single event loop per scenario) ───────────────────────

def test_create_run_and_persist(tmp_path):
    calls = []

    async def runner(tool, **kwargs):
        calls.append((tool, kwargs))
        return {"available": True, "os": "FakeOS"}

    async def scenario():
        plugin = SystemSchedulerPlugin()
        await plugin.setup(_ctx(tmp_path, runner, _safe_resolver()))
        try:
            created = await plugin._tool_create(
                name="hourly-info",
                tool="system.info",
                schedule={"kind": "interval", "seconds": 3600},
                arguments={},
                approved=True,
            )
            assert created["allowed"] is True
            job_id = created["job"]["id"]
            assert created["job"]["next_run_at"]

            ran = await plugin._tool_run_now(job_id=job_id, approved=True)
            assert ran["allowed"] is True
            assert ran["job"]["last_status"] == "ok"
            assert ran["job"]["run_count"] == 1
            return job_id
        finally:
            await plugin.teardown()

    job_id = asyncio.run(scenario())
    assert calls and calls[0][0] == "system.info"
    assert calls[0][1].get("approved") is True

    async def reload_scenario():
        plugin = SystemSchedulerPlugin()
        await plugin.setup(_ctx(tmp_path, runner, _safe_resolver(), poll=60))
        try:
            listing = await plugin._tool_list()
            return listing
        finally:
            await plugin.teardown()

    listing = asyncio.run(reload_scenario())
    assert listing["count"] == 1
    assert listing["jobs"][0]["id"] == job_id
    assert listing["jobs"][0]["run_count"] == 1


def test_create_gates_and_validation(tmp_path):
    async def runner(tool, **kwargs):
        return {}

    async def scenario():
        plugin = SystemSchedulerPlugin()
        await plugin.setup(_ctx(tmp_path, runner, _safe_resolver()))
        try:
            denied = await plugin._tool_create(
                name="x", tool="system.info",
                schedule={"kind": "interval", "seconds": 120}, approved=False,
            )
            assert denied["decision"] == "approval_required"

            dangerous = await plugin._tool_create(
                name="shell-job", tool="system.shell",
                schedule={"kind": "interval", "seconds": 120}, approved=True,
            )
            assert dangerous["allowed"] is False
            assert dangerous["decision"] == "blocked_policy"

            unknown = await plugin._tool_create(
                name="mystery", tool="nope.nope",
                schedule={"kind": "interval", "seconds": 120}, approved=True,
            )
            assert unknown["decision"] == "unknown_tool"

            bad_interval = await plugin._tool_create(
                name="too-fast", tool="system.info",
                schedule={"kind": "interval", "seconds": 5}, approved=True,
            )
            assert bad_interval["allowed"] is False

            await plugin._tool_create(
                name="dup", tool="system.info",
                schedule={"kind": "interval", "seconds": 120}, approved=True,
            )
            dup = await plugin._tool_create(
                name="dup", tool="system.info",
                schedule={"kind": "interval", "seconds": 120}, approved=True,
            )
            assert dup["decision"] == "duplicate"
        finally:
            await plugin.teardown()

    asyncio.run(scenario())


def test_create_blocked_when_disabled(tmp_path):
    async def scenario():
        plugin = SystemSchedulerPlugin()
        await plugin.setup(_ctx(tmp_path, enabled=False))
        try:
            listing = await plugin._tool_list()
            assert listing["enabled"] is False
            result = await plugin._tool_create(
                name="x", tool="system.info",
                schedule={"kind": "interval", "seconds": 120}, approved=True,
            )
            assert result["decision"] == "disabled"
        finally:
            await plugin.teardown()

    asyncio.run(scenario())


def test_delete_and_set_enabled(tmp_path):
    async def runner(tool, **kwargs):
        return {"available": True}

    async def scenario():
        plugin = SystemSchedulerPlugin()
        await plugin.setup(_ctx(tmp_path, runner, _safe_resolver()))
        try:
            created = await plugin._tool_create(
                name="temp", tool="system.info",
                schedule={"kind": "daily", "time": "08:00"}, approved=True,
            )
            job_id = created["job"]["id"]
            toggled = await plugin._tool_set_enabled(job_id=job_id, enabled=False, approved=True)
            assert toggled["job"]["enabled"] is False
            denied = await plugin._tool_delete(job_id=job_id, approved=False)
            assert denied["decision"] == "approval_required"
            deleted = await plugin._tool_delete(job_id=job_id, approved=True)
            assert deleted["allowed"] is True
            listing = await plugin._tool_list()
            assert listing["count"] == 0
        finally:
            await plugin.teardown()

    asyncio.run(scenario())


def test_once_job_runs_via_loop(tmp_path):
    calls = []

    async def runner(tool, **kwargs):
        calls.append(tool)
        return {"available": True}

    async def scenario():
        plugin = SystemSchedulerPlugin()
        await plugin.setup(_ctx(tmp_path, runner, _safe_resolver(), poll=1))
        try:
            soon = datetime.now(timezone.utc).timestamp() + 1.5
            at = datetime.fromtimestamp(soon, tz=timezone.utc).isoformat()
            created = await plugin._tool_create(
                name="once-soon", tool="system.info",
                schedule={"kind": "once", "at": at}, approved=True,
            )
            assert created["allowed"] is True
            job_id = created["job"]["id"]
            await asyncio.sleep(3.0)
            job = await plugin._tool_get(job_id=job_id)
            return job["job"]
        finally:
            await plugin.teardown()

    job = asyncio.run(scenario())
    assert calls == ["system.info"]
    assert job["run_count"] == 1
    assert job["enabled"] is False  # exhausted one-shot disables itself


def test_run_job_refuses_now_dangerous_tool(tmp_path):
    """A tampered schedules.json cannot bypass the dangerous-tool refusal."""
    calls = []

    async def runner(tool, **kwargs):
        calls.append(tool)
        return {"available": True}

    async def scenario():
        plugin = SystemSchedulerPlugin()
        await plugin.setup(_ctx(tmp_path, runner, _safe_resolver()))
        try:
            tampered = {
                "id": "evil-job",
                "name": "evil",
                "tool": "system.shell",
                "schedule": {"kind": "interval", "seconds": 60},
                "arguments": {"command": "echo pwned", "approved": False},
                "enabled": True,
            }
            plugin.jobs.append(tampered)
            result = await plugin._run_job(tampered, scheduled=True)
            return result, tampered
        finally:
            await plugin.teardown()

    result, job = asyncio.run(scenario())
    assert result["allowed"] is False
    assert result["decision"] == "blocked"
    assert calls == []
    assert job["last_status"] == "blocked"

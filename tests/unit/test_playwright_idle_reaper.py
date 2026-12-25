from __future__ import annotations

import asyncio
import subprocess
import sys
import time
from pathlib import Path

import yaml

from jarvis_one.platform import playwright_mcp


def _reset_state(monkeypatch) -> None:
    monkeypatch.setitem(playwright_mcp._STATE, "pw", None)
    monkeypatch.setitem(playwright_mcp._STATE, "browser", None)
    monkeypatch.setitem(playwright_mcp._STATE, "context", None)
    monkeypatch.setitem(playwright_mcp._STATE, "page", None)
    monkeypatch.setitem(playwright_mcp._STATE, "tabs", [])
    monkeypatch.setitem(playwright_mcp._STATE, "active_tab", 0)
    monkeypatch.setitem(playwright_mcp._STATE, "last_activity", 0.0)
    monkeypatch.setitem(playwright_mcp._STATE, "reaper_task", None)
    monkeypatch.setitem(playwright_mcp._STATE, "child_pids", set())


def test_last_activity_updated_on_browser_tool_calls(monkeypatch):
    _reset_state(monkeypatch)

    class Page:
        url = "https://fixture.example/"

        def is_closed(self):
            return False

        async def set_viewport_size(self, viewport):
            pass

        async def title(self):
            return "Fixture"

        def locator(self, selector):
            class Locator:
                @property
                def first(self):
                    return self

                async def click(self, timeout):
                    pass

            return Locator()

    monkeypatch.setitem(playwright_mcp._STATE, "page", Page())
    before = time.monotonic()

    async def scenario():
        res = await playwright_mcp.handle_browser_tool("browser_click", {"selector": "#go"})
        assert res["ok"] is True
        first_ts = playwright_mcp._STATE["last_activity"]
        assert first_ts >= before
        await asyncio.sleep(0.02)
        res2 = await playwright_mcp.handle_browser_tool("browser_click", {"selector": "#go"})
        assert res2["ok"] is True
        second_ts = playwright_mcp._STATE["last_activity"]
        assert second_ts > first_ts

    asyncio.run(scenario())


def test_idle_reaper_closes_full_browser_after_timeout(monkeypatch):
    _reset_state(monkeypatch)
    assert playwright_mcp.DEFAULT_IDLE_TIMEOUT_SECONDS == 120.0
    monkeypatch.setenv("JARVIS_PLAYWRIGHT_IDLE_TIMEOUT_S", "0.06")

    closed = {"page": False, "context": False, "browser": False, "pw": False}

    class FakePage:
        def is_closed(self):
            return closed["page"]

        async def close(self):
            closed["page"] = True

    class FakeContext:
        async def close(self):
            closed["context"] = True

    class FakeBrowser:
        async def close(self):
            closed["browser"] = True

    class FakePlaywright:
        async def stop(self):
            closed["pw"] = True

    monkeypatch.setitem(playwright_mcp._STATE, "page", FakePage())
    monkeypatch.setitem(playwright_mcp._STATE, "context", FakeContext())
    monkeypatch.setitem(playwright_mcp._STATE, "browser", FakeBrowser())
    monkeypatch.setitem(playwright_mcp._STATE, "pw", FakePlaywright())
    monkeypatch.setitem(playwright_mcp._STATE, "last_activity", time.monotonic())

    async def scenario():
        task = playwright_mcp.ensure_idle_reaper(check_interval=0.02)
        assert task is not None
        try:
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline and not closed["browser"]:
                await asyncio.sleep(0.02)
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    asyncio.run(scenario())

    assert closed == {"page": True, "context": True, "browser": True, "pw": True}
    assert playwright_mcp._STATE["browser"] is None
    assert playwright_mcp._STATE["context"] is None
    assert playwright_mcp._STATE["page"] is None
    assert playwright_mcp._STATE["pw"] is None


def test_close_browser_uses_wait_for_timeout_and_cleans_state(monkeypatch):
    _reset_state(monkeypatch)
    assert playwright_mcp.CLOSE_TIMEOUT_SECONDS == 5.0

    seen_timeouts: list[float] = []
    pw_stopped = {"value": False}

    class HangingBrowser:
        async def close(self):
            await asyncio.sleep(10.0)

    class FakePlaywright:
        async def stop(self):
            pw_stopped["value"] = True

    real_wait_for = asyncio.wait_for

    async def spy_wait_for(aw, timeout):
        seen_timeouts.append(timeout)
        effective = 0.05 if timeout == 5.0 and getattr(aw, "__name__", "") == "close" else timeout
        return await real_wait_for(aw, timeout=effective)

    monkeypatch.setattr(playwright_mcp.asyncio, "wait_for", spy_wait_for)
    monkeypatch.setitem(playwright_mcp._STATE, "browser", HangingBrowser())
    monkeypatch.setitem(playwright_mcp._STATE, "pw", FakePlaywright())

    result = asyncio.run(playwright_mcp._close_browser())

    assert result["ok"] is True
    assert result["closed"] is True
    assert result["timed_out"] is True
    assert all(t == 5.0 for t in seen_timeouts)
    assert pw_stopped["value"] is True
    assert playwright_mcp._STATE["browser"] is None
    assert playwright_mcp._STATE["pw"] is None


def test_orphan_pid_sweep_on_close_timeout_and_exception(monkeypatch):
    _reset_state(monkeypatch)

    # 1) Timeout case: spawn real dummy child process and ensure it gets swept.
    proc_timeout = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        class HangingBrowser:
            async def close(self):
                await asyncio.sleep(5.0)

        monkeypatch.setitem(playwright_mcp._STATE, "browser", HangingBrowser())
        monkeypatch.setitem(playwright_mcp._STATE, "child_pids", {proc_timeout.pid})

        result = asyncio.run(playwright_mcp._close_browser(close_timeout=0.05))

        assert result["timed_out"] is True
        assert proc_timeout.pid in result["swept_pids"]
        assert playwright_mcp._STATE["child_pids"] == set()
        assert proc_timeout.wait(timeout=2.0) is not None
    finally:
        if proc_timeout.poll() is None:
            proc_timeout.kill()
            proc_timeout.wait(timeout=2.0)

    # 2) Exception case: browser.close() raises, orphan PID is still swept.
    proc_err = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        class BrokenBrowser:
            async def close(self):
                raise RuntimeError("IPC pipe broken")

        monkeypatch.setitem(playwright_mcp._STATE, "browser", BrokenBrowser())
        monkeypatch.setitem(playwright_mcp._STATE, "child_pids", {proc_err.pid})

        result = asyncio.run(playwright_mcp._close_browser(close_timeout=0.5))

        assert result["timed_out"] is False
        assert proc_err.pid in result["swept_pids"]
        assert playwright_mcp._STATE["child_pids"] == set()
        assert proc_err.wait(timeout=2.0) is not None
    finally:
        if proc_err.poll() is None:
            proc_err.kill()
            proc_err.wait(timeout=2.0)


def test_mcp_servers_yaml_playwright_auto_connect_enabled():
    cfg = yaml.safe_load(Path("configs/mcp_servers.yaml").read_text(encoding="utf-8"))
    by_name = {entry["name"]: entry for entry in cfg["servers"]}
    assert by_name["playwright"]["enabled"] is True
    assert by_name["playwright"]["auto_connect"] is True
    assert by_name["filesystem"]["enabled"] is False
    assert by_name["github"]["enabled"] is False

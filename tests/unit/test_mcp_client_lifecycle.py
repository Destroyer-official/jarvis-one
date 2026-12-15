"""Lifecycle tests for `platform/mcp_client.MCPSSEClient` with fake sessions.

The real `mcp` SDK objects are replaced (monkeypatched module globals) by a
fake SSE transport + fake `ClientSession`, so connect/close races, timeouts
and disconnect behaviour run deterministically without a server. Each test
drives one `asyncio.run` scenario, matching the style of the other unit
tests in this repo.
"""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

import jarvis_one.platform.mcp_client as mc
from jarvis_one.platform.mcp_client import (
    MCPCallError,
    MCPConnectionError,
    MCPUnavailableError,
    MCPSSEClient,
)

URL = "http://fake.invalid/sse"


def _text_result(text="ok", *, is_error=False):
    block = SimpleNamespace(type="text", text=text)
    return SimpleNamespace(
        content=[block], is_error=is_error, structured_content=None, structuredContent=None
    )


def _tool(name="echo"):
    return SimpleNamespace(
        name=name, title=None, description=f"{name} tool",
        input_schema={"type": "object", "properties": {}},
        inputSchema=None, annotations=None,
    )


@pytest.fixture()
def fake_mcp(monkeypatch):
    """Install a configurable fake SSE transport + ClientSession."""

    class FakeSession:
        init_delay = 0.0
        init_error = None
        tools: list = []
        call_result = None
        call_error = None
        calls: list = []

        def __init__(self, read_stream, write_stream, read_timeout_seconds=None):
            self.read_stream = read_stream
            self.write_stream = write_stream

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def initialize(self):
            if self.init_delay:
                await asyncio.sleep(self.init_delay)
            if self.init_error is not None:
                raise self.init_error
            return SimpleNamespace(serverInfo={"name": "fake-mcp", "version": "1"})

        async def list_tools(self):
            return SimpleNamespace(tools=list(self.tools))

        async def call_tool(self, name, arguments):
            type(self).calls.append((name, dict(arguments or {})))
            if self.call_error is not None:
                raise self.call_error
            return self.call_result or _text_result()

    @asynccontextmanager
    async def fake_sse(url, headers=None, timeout=None, sse_read_timeout=None):
        yield ("read-stream", "write-stream")

    monkeypatch.setattr(mc, "sse_client", fake_sse)
    monkeypatch.setattr(mc, "ClientSession", FakeSession)
    return SimpleNamespace(session=FakeSession, sse=fake_sse)


async def _until(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.01)
    return predicate()


def _runner_tasks():
    return [t for t in asyncio.all_tasks() if t.get_name().startswith("mcp-sse-")]


# ── happy path ──────────────────────────────────────────────────────────────

def test_connect_list_and_call_tools(fake_mcp):
    fake_mcp.session.tools = [_tool("echo")]

    async def scenario():
        client = MCPSSEClient(URL, call_timeout=5)
        await client.connect()
        assert client.connected is True
        status = client.status()
        assert status["connected"] is True
        assert status["server_info"]["name"] == "fake-mcp"
        tools = await client.list_tools()
        assert [t["name"] for t in tools] == ["echo"]
        result = await client.call_tool("echo", {"x": 1})
        assert result["is_error"] is False
        assert result["text"] == "ok"
        assert fake_mcp.session.calls == [("echo", {"x": 1})]
        await client.close()
        assert client.connected is False

    asyncio.run(scenario())


def test_submit_requires_connection(fake_mcp):
    async def scenario():
        client = MCPSSEClient(URL, call_timeout=5)
        with pytest.raises(MCPConnectionError, match="Not connected"):
            await client.list_tools()

    asyncio.run(scenario())


def test_factory_exception_propagates_and_runner_survives(fake_mcp):
    async def scenario():
        client = MCPSSEClient(URL, call_timeout=5)
        await client.connect()
        fake_mcp.session.call_error = RuntimeError("remote exploded")
        with pytest.raises(RuntimeError, match="remote exploded"):
            await client.call_tool("echo", {})
        fake_mcp.session.call_error = None
        result = await client.call_tool("echo", {})
        assert result["text"] == "ok"
        await client.close()

    asyncio.run(scenario())


def test_call_tool_remote_error_raises_call_error(fake_mcp):
    fake_mcp.session.call_result = _text_result("bad thing", is_error=True)

    async def scenario():
        client = MCPSSEClient(URL, call_timeout=5)
        await client.connect()
        with pytest.raises(MCPCallError, match="bad thing"):
            await client.call_tool("echo", {})
        await client.close()

    asyncio.run(scenario())


# ── connect failures ────────────────────────────────────────────────────────

def test_connect_unavailable_sdk(fake_mcp, monkeypatch):
    monkeypatch.setattr(mc, "MCP_SDK_AVAILABLE", False)

    async def scenario():
        client = MCPSSEClient(URL)
        assert client.available is False
        with pytest.raises(MCPUnavailableError):
            await client.connect()

    asyncio.run(scenario())


def test_connect_timeout_is_prompt(fake_mcp):
    fake_mcp.session.init_delay = 10.0

    async def scenario():
        client = MCPSSEClient(URL, connect_timeout=0.3, call_timeout=5)
        started = time.monotonic()
        with pytest.raises(MCPConnectionError, match="Timed out"):
            await client.connect()
        elapsed = time.monotonic() - started
        assert elapsed < 2.0, f"connect timeout took {elapsed:.2f}s (promised 0.3s)"
        assert client.connected is False

    asyncio.run(scenario())


def test_connect_handshake_failure_reported(fake_mcp):
    fake_mcp.session.init_error = RuntimeError("boom handshake")

    async def scenario():
        client = MCPSSEClient(URL, connect_timeout=5, call_timeout=5)
        with pytest.raises(MCPConnectionError, match="boom handshake"):
            await client.connect()
        assert client.connected is False
        assert "boom handshake" in (client.status()["error"] or "")
        with pytest.raises(MCPConnectionError, match="Not connected"):
            await client.list_tools()

    asyncio.run(scenario())


# ── disconnect / timeout while calls are in flight ──────────────────────────

def test_disconnect_mid_call_resolves_inflight_and_queued(fake_mcp):
    """Runner death fails BOTH the running factory's future and queued ones.

    Regression: the in-flight future used to be abandoned (its caller hung
    until its own call timeout) because only queued items were drained.
    """

    async def scenario():
        client = MCPSSEClient(URL, call_timeout=30)
        await client.connect()
        factory_started = asyncio.Event()
        factory_cancelled = asyncio.Event()

        async def slow(session):
            factory_started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                factory_cancelled.set()
                raise
            return "never"

        async def fast(session):
            return "fast"

        inflight = asyncio.create_task(client._submit(slow))
        await asyncio.wait_for(factory_started.wait(), 2)
        queued = asyncio.create_task(client._submit(fast))
        await asyncio.sleep(0.1)  # let the fast call land in the queue

        runner = client._task
        assert runner is not None
        runner.cancel()
        await asyncio.gather(runner, return_exceptions=True)

        for task in (inflight, queued):
            with pytest.raises(MCPConnectionError, match="closed"):
                await asyncio.wait_for(asyncio.shield(task), timeout=2)
        assert await _until(factory_cancelled.is_set)
        await client.close()

    asyncio.run(scenario())


def test_submit_timeout_cancels_factory_and_unblocks_queue(fake_mcp):
    """A caller-side timeout must cancel the factory, not wedge the queue.

    Regression: the timed-out factory kept running inside the runner, so
    every later call blocked behind it until it finished on its own.
    """

    async def scenario():
        client = MCPSSEClient(URL, call_timeout=30)
        await client.connect()
        started = asyncio.Event()
        cancelled = asyncio.Event()
        finished = asyncio.Event()

        async def slow(session):
            started.set()
            try:
                await asyncio.sleep(2)
            except asyncio.CancelledError:
                cancelled.set()
                raise
            finally:
                finished.set()
            return "slow"

        async def fast(session):
            return "fast-done"

        slow_task = asyncio.create_task(client._submit(slow, timeout=0.2))
        await asyncio.wait_for(started.wait(), 2)
        fast_task = asyncio.create_task(client._submit(fast, timeout=5))

        t0 = time.monotonic()
        with pytest.raises(MCPConnectionError, match="timed out"):
            await slow_task
        assert time.monotonic() - t0 < 1.0
        assert await _until(cancelled.is_set), "timed-out factory was not cancelled"

        result = await asyncio.wait_for(fast_task, timeout=2)
        assert result == "fast-done"
        assert time.monotonic() - t0 < 1.5, "queued call waited for the abandoned factory"
        await client.close()

    asyncio.run(scenario())


# ── close() lifecycle ───────────────────────────────────────────────────────

def test_close_idempotent_sequential_concurrent_and_before_connect(fake_mcp):
    async def scenario():
        fresh = MCPSSEClient(URL, call_timeout=5)
        await fresh.close()  # never connected: must be a no-op
        await fresh.close()

        client = MCPSSEClient(URL, call_timeout=5)
        await client.connect()
        await client.close()
        await client.close()  # sequential second close
        assert client.connected is False
        assert client._task is None

        await client.connect()  # reconnect, then concurrent closes
        await asyncio.gather(client.close(), client.close(), client.close())
        assert client.connected is False
        assert client._task is None
        assert _runner_tasks() == []

    asyncio.run(scenario())


def test_close_racing_connect_fails_connect_promptly(fake_mcp):
    """close() during the handshake: connect() must fail, not spuriously
    succeed, and close() must not wait out the handshake."""
    fake_mcp.session.init_delay = 2.0

    async def scenario():
        client = MCPSSEClient(URL, connect_timeout=5, call_timeout=5)
        connect_task = asyncio.create_task(client.connect())
        await asyncio.sleep(0.1)
        t0 = time.monotonic()
        await client.close()
        assert time.monotonic() - t0 < 1.5, "close() waited for the stuck handshake"
        with pytest.raises(MCPConnectionError, match="closed during handshake"):
            await asyncio.wait_for(connect_task, timeout=2)
        assert client.connected is False

    asyncio.run(scenario())


def test_concurrent_connect_coalesces_to_single_runner(fake_mcp):
    """Two racing connect() calls share one attempt/runner.

    Regression: each spawned its own runner and queue; the loser's timeout
    path then closed the winner's session, leaving `connected == False`
    after a reported success.
    """

    async def scenario():
        client = MCPSSEClient(URL, connect_timeout=5, call_timeout=5)
        await asyncio.gather(client.connect(), client.connect())
        assert client.connected is True
        assert len(_runner_tasks()) == 1
        assert await client.list_tools() == []
        await client.close()
        assert _runner_tasks() == []

    asyncio.run(scenario())


def test_close_lets_prompt_inflight_call_finish(fake_mcp):
    """Graceful close: a call finishing inside the grace delivers its result."""

    async def scenario():
        client = MCPSSEClient(URL, call_timeout=5)
        await client.connect()
        started = asyncio.Event()

        async def almost_done(session):
            started.set()
            await asyncio.sleep(0.2)
            return "done"

        submit_task = asyncio.create_task(client._submit(almost_done))
        await asyncio.wait_for(started.wait(), 2)
        await client.close()
        assert await submit_task == "done"
        assert client.connected is False

    asyncio.run(scenario())


def test_reconnect_after_close(fake_mcp):
    fake_mcp.session.tools = [_tool("echo")]

    async def scenario():
        client = MCPSSEClient(URL, call_timeout=5)
        await client.connect()
        await client.close()
        await client.connect()
        assert client.connected is True
        assert [t["name"] for t in await client.list_tools()] == ["echo"]
        await client.close()

    asyncio.run(scenario())

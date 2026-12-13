"""MCP transport integration: streamable HTTP server + Burp client over SSE.

Both tests spawn real server subprocesses on loopback ports:
  * the JARVIS MCP server itself via `--transport http`, driven by the
    SDK streamable-HTTP client;
  * the same registry served over legacy SSE by the fixture script,
    driven through the security_burp plugin's own MCPSSEClient (the
    exact client Burp Suite's MCP endpoint is spoken to), with scope
    and dry-run policy checks. This proves the Burp client path against
    a genuine SDK 2.x SSE server; real Burp remains the gated acceptance.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("mcp")
pytestmark = [pytest.mark.integration, pytest.mark.slow]

ROOT = Path(__file__).resolve().parents[2]


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def _wait_port(port: int, timeout: float = 180.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection("127.0.0.1", port), timeout=2
            )
            writer.close()
            return
        except OSError:
            await asyncio.sleep(0.5)
    raise TimeoutError(f"port {port} never opened")


async def _http_roundtrip(port: int) -> dict:
    from mcp.client.session import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async with streamable_http_client(f"http://127.0.0.1:{port}/mcp") as streams:
        read_stream, write_stream = streams[0], streams[1]
        async with ClientSession(read_stream, write_stream) as session:
            await asyncio.wait_for(session.initialize(), timeout=120)
            listed = await asyncio.wait_for(session.list_tools(), timeout=60)
            called = await asyncio.wait_for(session.call_tool("system.info", {}), timeout=120)
            payload = json.loads(called.content[0].text) if called.content else {}
            return {"names": [t.name for t in listed.tools], "info": payload}


def test_mcp_http_roundtrip():
    port = _free_port()
    env = {**os.environ, "PYTHONPATH": "src"}
    proc = subprocess.Popen(
        [sys.executable, "-m", "jarvis_one.cli.main", "mcp", "--transport", "http", "--port", str(port)],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        async def exercise():
            await _wait_port(port)
            return await _http_roundtrip(port)

        result = asyncio.run(exercise())
        assert "system.info" in result["names"]
        assert result["info"].get("available") is True
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


async def _burp_exercise(port: int, tmp_path: Path) -> dict:
    from jarvis_one.platform.events import EventBus
    from jarvis_one.platform.plugin import PluginContext
    from jarvis_one.plugins.security_burp.plugin import BurpSecurityPlugin

    plugin = BurpSecurityPlugin()
    await plugin.setup(
        PluginContext(
            settings={
                "security_burp": {
                    "enabled": True,
                    "mcp_url": f"http://127.0.0.1:{port}/sse",
                    "scope_file": "configs/security_scope.yaml",
                    "audit_log": str(tmp_path / "security_audit.jsonl"),
                    "allow_active": False,
                    "require_approval": True,
                    "connect_timeout": 20.0,
                    "call_timeout": 30.0,
                }
            },
            events=EventBus(),
        )
    )
    try:
        status = await plugin._tool_status(probe=True)
        listing = await plugin._tool_list_tools()
        scope = await plugin._tool_scope_check("http://127.0.0.1/")
        # dry_run with a Burp read-class tool: policy passes, never contacted.
        dry = await plugin._tool_call(tool="scope_check", arguments={"target": "http://127.0.0.1/"}, approved=True, dry_run=True)
        # active-class tool without approval: blocked by policy (allow_active off).
        blocked = await plugin._tool_call(tool="send_request", arguments={}, approved=False, dry_run=True)
        return {"status": status, "listing": listing, "scope": scope, "dry_run": dry, "blocked": blocked}
    finally:
        client = plugin._client
        if client is not None:
            try:
                await client.close()
            except Exception:  # noqa: BLE001
                pass
        await plugin.teardown()


def test_burp_plugin_against_sse_fixture(tmp_path):
    port = _free_port()
    env = {**os.environ, "PYTHONPATH": "src"}
    proc = subprocess.Popen(
        [sys.executable, "scripts/dev/mcp_sse_fixture_server.py", str(port)],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        async def exercise():
            await _wait_port(port)
            return await _burp_exercise(port, tmp_path)

        result = asyncio.run(exercise())
        probe = result["status"].get("probe") or {}
        assert probe.get("connected") is True, result["status"]
        tool_names = [str(t.get("name", "")) for t in result["listing"].get("tools", [])]
        assert any("system.info" in name for name in tool_names), tool_names[:5]
        assert result["scope"].get("in_scope") is True
        assert result["dry_run"].get("decision") == "dry_run"
        assert result["blocked"].get("allowed") is False
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

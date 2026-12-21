"""Real MCP-over-stdio round-trip against a subprocess server (opt-in heavy)."""

from __future__ import annotations

import asyncio
import json
import os
import sys

import pytest

pytest.importorskip("mcp")
pytestmark = [pytest.mark.integration, pytest.mark.slow]

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


async def _exercise() -> dict:
    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "jarvis_one.cli.main", "mcp", "--standalone"],
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": "src"},
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await asyncio.wait_for(session.initialize(), timeout=180)
            listed = await asyncio.wait_for(session.list_tools(), timeout=60)
            names = [t.name for t in listed.tools]
            info = await asyncio.wait_for(session.call_tool("system.info", {}), timeout=120)
            info_payload = json.loads(info.content[0].text) if info.content else {}
            shell = await asyncio.wait_for(session.call_tool("system.shell", {"argv": ["echo", "hi"]}), timeout=60)
            shell_payload = json.loads(shell.content[0].text) if shell.content else {}
            return {"names": names, "info": info_payload, "shell": shell_payload, "shell_is_error": bool(shell.is_error)}


def test_mcp_stdio_roundtrip():
    result = asyncio.run(_exercise())
    assert "system.info" in result["names"]
    assert "forge.audit" in result["names"]
    assert len(result["names"]) >= 50
    assert result["info"].get("available") is True
    assert result["shell"].get("decision") == "blocked_policy"

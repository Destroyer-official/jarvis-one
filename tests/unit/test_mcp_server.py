"""Unit tests for the MCP server policy + tool definitions (fake registry)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from jarvis_one.platform import mcp_server
from jarvis_one.platform.plugin import ToolSpec


class FakePlugin:
    def __init__(self, name, specs):
        self._name = name
        self._specs = specs

    @property
    def name(self):
        return self._name

    def tools(self):
        return list(self._specs)


def _specs():
    async def info_handler():
        return {"os": "FakeOS"}

    async def shell_handler(argv=None, approved=False):
        return {"ok": True}

    return [
        ToolSpec("system.info", "Info", info_handler, safety="safe", category="system"),
        ToolSpec("system.shell", "Shell", shell_handler, safety="dangerous", category="system"),
        ToolSpec("things.echo", "Echo", info_handler, parameters={"type": "object", "properties": {"x": {"type": "string"}}}, safety="caution", category="things"),
    ]


class FakeRegistry:
    def __init__(self):
        self._specs = {s.name: s for s in _specs()}
        self.plugins = {"system_os": FakePlugin("system_os", _specs()[:2]), "things": FakePlugin("things", _specs()[2:])}
        self.ran: list[tuple] = []

    async def ensure_tool(self, name):
        return self._specs.get(name)

    async def run_tool(self, name, **kwargs):
        self.ran.append((name, kwargs))
        spec = self._specs[name]
        result = spec.handler(**{k: v for k, v in kwargs.items() if k in {"argv", "approved"}}) if name == "system.shell" else spec.handler()
        if asyncio.iscoroutine(result):
            result = await result
        return result


def test_build_tool_definitions():
    definitions = mcp_server.build_tool_definitions(FakeRegistry())
    names = [d["name"] for d in definitions]
    assert names == ["system.info", "system.shell", "things.echo"]
    echo = next(d for d in definitions if d["name"] == "things.echo")
    assert echo["inputSchema"]["properties"] == {"x": {"type": "string"}}
    info = next(d for d in definitions if d["name"] == "system.info")
    assert info["inputSchema"] == {"type": "object", "properties": {}}
    assert info["safety"] == "safe"


def test_call_safe_tool():
    registry = FakeRegistry()
    result = asyncio.run(mcp_server.call_tool_by_name(registry, "system.info", {}))
    assert result["os"] == "FakeOS"
    assert result["tool"] == "system.info"


def test_call_dangerous_blocked_by_default():
    registry = FakeRegistry()
    result = asyncio.run(mcp_server.call_tool_by_name(registry, "system.shell", {"argv": ["echo"]}))
    assert result["allowed"] is False
    assert result["decision"] == "blocked_policy"
    assert registry.ran == []  # never executed


def test_call_dangerous_allowed_with_opt_in():
    registry = FakeRegistry()
    result = asyncio.run(
        mcp_server.call_tool_by_name(registry, "system.shell", {"argv": ["echo"]}, allow_dangerous=True)
    )
    assert result["ok"] is True
    assert registry.ran


def test_call_unknown_tool():
    result = asyncio.run(mcp_server.call_tool_by_name(FakeRegistry(), "nope.nope", {}))
    assert result["allowed"] is False
    assert "unknown tool" in result["error"]


def test_allow_dangerous_env():
    assert mcp_server.allow_dangerous_from_env({"JARVIS_MCP_ALLOW_DANGEROUS": "1"}) is True
    assert mcp_server.allow_dangerous_from_env({"JARVIS_MCP_ALLOW_DANGEROUS": "0"}) is False
    assert mcp_server.allow_dangerous_from_env({}) is False


def test_build_server_object():
    pytest.importorskip("mcp")
    server = mcp_server.build_server(FakeRegistry())
    assert server is not None

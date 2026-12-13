"""Unit tests for PluginRegistry lifecycle and lazy tool setup."""

from __future__ import annotations

import asyncio

from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import JarvisPlugin, PluginContext, ToolSpec
from jarvis_one.platform.registry import PluginRegistry


class FakePlugin(JarvisPlugin):
    def __init__(self, name: str, tool_names: list[str], fail: bool = False) -> None:
        self.name = name
        self.version = "1.0.0"
        self.capabilities = ("fake",)
        self._tool_names = tool_names
        self.fail = fail
        self.setup_calls = 0
        self.teardown_calls = 0

    async def setup(self, context: PluginContext) -> None:
        self.setup_calls += 1
        if self.fail:
            raise RuntimeError("boom")

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name=tool_name,
                description="fake",
                handler=lambda **_: {"ok": True},
            )
            for tool_name in self._tool_names
        ]

    async def teardown(self) -> None:
        self.teardown_calls += 1


def make_registry(*plugins: FakePlugin) -> PluginRegistry:
    reg = PluginRegistry(PluginContext(settings={}, events=EventBus()))
    for plugin in plugins:
        reg.register(plugin)
    return reg


def test_ensure_tool_sets_up_only_the_owning_plugin():
    first = FakePlugin("first", ["first.echo"])
    second = FakePlugin("second", ["second.echo"])
    reg = make_registry(first, second)

    tool = asyncio.run(reg.ensure_tool("second.echo"))

    assert tool is not None
    assert tool.name == "second.echo"
    assert second.setup_calls == 1
    assert first.setup_calls == 0
    assert "first.echo" not in reg.tools


def test_ensure_tool_is_idempotent():
    plugin = FakePlugin("only", ["only.echo"])
    reg = make_registry(plugin)

    asyncio.run(reg.ensure_tool("only.echo"))
    asyncio.run(reg.ensure_tool("only.echo"))

    assert plugin.setup_calls == 1


def test_ensure_tool_unknown_returns_none():
    reg = make_registry(FakePlugin("only", ["only.echo"]))
    assert asyncio.run(reg.ensure_tool("missing.tool")) is None


def test_setup_failure_is_isolated():
    broken = FakePlugin("broken", ["broken.echo"], fail=True)
    healthy = FakePlugin("healthy", ["healthy.echo"])
    reg = make_registry(broken, healthy)

    assert asyncio.run(reg.ensure_tool("broken.echo")) is None
    assert "broken" in reg.failures

    tool = asyncio.run(reg.ensure_tool("healthy.echo"))
    assert tool is not None
    assert healthy.setup_calls == 1


def test_setup_all_registers_every_tool():
    reg = make_registry(
        FakePlugin("a", ["a.one", "a.two"]),
        FakePlugin("b", ["b.one"]),
    )

    asyncio.run(reg.setup_all())

    assert set(reg.tools) == {"a.one", "a.two", "b.one"}
    assert all(entry["setup"] for entry in reg.status())


def test_teardown_calls_plugins_in_reverse_order():
    order: list[str] = []

    class OrderedPlugin(FakePlugin):
        async def teardown(self) -> None:
            order.append(self.name)

    reg = make_registry(OrderedPlugin("a", ["a.one"]), OrderedPlugin("b", ["b.one"]))
    asyncio.run(reg.setup_all())
    asyncio.run(reg.teardown_all())

    assert order == ["b", "a"]

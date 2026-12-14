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


_PLUGIN_SOURCE = '''
from jarvis_one.platform.plugin import JarvisPlugin, ToolSpec

class {cls}(JarvisPlugin):
    name = "{plug}"
    version = "1.0.0"
    capabilities = ("fake",)
    async def setup(self, context):
        self._ctx = context
    def tools(self):
        return [ToolSpec("{plug}.ping", "ping", self._ping, safety="safe", category="fake")]
    async def _ping(self):
        return {{"pong": True, "plugin": "{plug}"}}
'''


def test_refresh_discovery_picks_up_new_plugin(tmp_path, monkeypatch):
    """A plugin package created after startup becomes visible without restart."""
    package = tmp_path / "fakepkg"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "alpha.py").write_text(
        _PLUGIN_SOURCE.format(cls="AlphaPlugin", plug="alpha"), encoding="utf-8"
    )
    monkeypatch.syspath_prepend(str(tmp_path))

    registry = PluginRegistry(PluginContext(settings={}, events=EventBus()))
    assert registry.discover(package="fakepkg") == ["alpha"]

    # The forge writes a brand-new package at runtime:
    (package / "beta.py").write_text(
        _PLUGIN_SOURCE.format(cls="BetaPlugin", plug="beta"), encoding="utf-8"
    )

    spec = asyncio.run(registry.ensure_tool("beta.ping"))
    assert spec is not None
    assert spec.name == "beta.ping"
    assert "beta" in registry.plugins


def test_discovery_isolates_broken_plugin_imports(tmp_path, monkeypatch):
    """A plugin with a missing optional dependency must not hide healthy ones."""
    package = tmp_path / "brokenpkg"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "good.py").write_text(
        _PLUGIN_SOURCE.format(cls="GoodPlugin", plug="good"), encoding="utf-8"
    )
    (package / "bad.py").write_text(
        "raise RuntimeError('missing optional dependency')\n", encoding="utf-8"
    )
    monkeypatch.syspath_prepend(str(tmp_path))

    registry = PluginRegistry(PluginContext(settings={}, events=EventBus()))
    assert registry.discover(package="brokenpkg") == ["good"]
    assert "bad" in registry.failures
    assert "missing optional dependency" in registry.failures["bad"]
    assert asyncio.run(registry.ensure_tool("good.ping")) is not None

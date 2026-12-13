"""Unit tests for the approval-gated deep research plugin."""

from __future__ import annotations

import asyncio
import time

from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.registry import PluginRegistry
from jarvis_one.plugins.research_deep.plugin import ResearchDeepPlugin


class FakeRouter:
    __jarvis_router__ = True

    def __init__(self, ready: bool = True) -> None:
        self.ready = ready

    async def status(self):
        return {
            "router": True,
            "ready": self.ready,
            "available": ["fake"] if self.ready else [],
            "default": "fake",
        }


class FakePipeline:
    def __init__(self, report: str = "deep report") -> None:
        self.report = report
        self.calls: list[tuple[str, int]] = []
        self.error: Exception | None = None
        self.delay = 0.0

    def run_deep_research(self, topic: str, depth: int = 2) -> str:
        self.calls.append((topic, depth))
        if self.delay:
            time.sleep(self.delay)
        if self.error:
            raise self.error
        return self.report


def make_context(**settings) -> PluginContext:
    return PluginContext(settings=settings, events=EventBus(), models=FakeRouter())


def make_plugin(router=None, **overrides) -> ResearchDeepPlugin:
    plugin = ResearchDeepPlugin()
    settings = {
        "research_deep": {
            "enabled": True,
            "require_approval": True,
            "max_depth": 2,
            "timeout": 30,
            **overrides,
        }
    }
    context = PluginContext(
        settings=settings,
        events=EventBus(),
        models=router if router is not None else FakeRouter(),
    )
    asyncio.run(plugin.setup(context))
    return plugin


# ── registration ────────────────────────────────────────────────────────────

def test_plugin_is_discovered():
    registry = PluginRegistry(make_context())
    discovered = registry.discover()
    assert "research_deep" in discovered
    assert isinstance(registry.plugins["research_deep"], ResearchDeepPlugin)


def test_tools_are_declared():
    plugin = make_plugin()
    assert {spec.name for spec in plugin.tools()} == {
        "research.deep_status",
        "research.deep_run",
    }
    run = next(spec for spec in plugin.tools() if spec.name == "research.deep_run")
    assert run.safety == "caution"


# ── gates ───────────────────────────────────────────────────────────────────

def test_disabled_plugin_blocks_run():
    plugin = make_plugin(enabled=False)
    result = asyncio.run(plugin._tool_run("quantum computing", approved=True))
    assert result["decision"] == "disabled"


def test_run_requires_approval():
    plugin = make_plugin()
    result = asyncio.run(plugin._tool_run("quantum computing"))
    assert result["decision"] == "approval_required"


def test_run_rejects_short_topic():
    plugin = make_plugin()
    result = asyncio.run(plugin._tool_run("a", approved=True))
    assert result["decision"] == "invalid_topic"


def test_run_reports_missing_router():
    plugin = ResearchDeepPlugin()
    asyncio.run(
        plugin.setup(
            PluginContext(
                settings={"research_deep": {"enabled": True}},
                events=EventBus(),
                models=None,
            )
        )
    )
    result = asyncio.run(plugin._tool_run("quantum computing", approved=True))
    assert result["decision"] == "unavailable"
    assert "not attached" in result["reason"]


def test_run_reports_unready_router():
    plugin = make_plugin(router=FakeRouter(ready=False))
    result = asyncio.run(plugin._tool_run("quantum computing", approved=True))
    assert result["decision"] == "unavailable"
    assert "no local model" in result["reason"]


# ── execution ───────────────────────────────────────────────────────────────

def test_run_executes_pipeline_and_clamps_depth():
    plugin = make_plugin(max_depth=2)
    pipeline = FakePipeline("final report")
    plugin.pipeline_factory = lambda router: pipeline

    result = asyncio.run(
        plugin._tool_run("quantum computing", depth=3, approved=True)
    )

    assert result["available"] is True
    assert result["decision"] == "completed"
    assert result["depth"] == 2
    assert result["report"] == "final report"
    assert result["chars"] == len("final report")
    assert pipeline.calls == [("quantum computing", 2)]


def test_run_returns_pipeline_error_honestly():
    plugin = make_plugin()
    pipeline = FakePipeline()
    pipeline.error = RuntimeError("network down")
    plugin.pipeline_factory = lambda router: pipeline

    result = asyncio.run(plugin._tool_run("quantum computing", approved=True))

    assert result["available"] is False
    assert result["decision"] == "error"
    assert "network down" in result["error"]


def test_run_times_out():
    plugin = make_plugin()
    plugin.timeout = 1
    pipeline = FakePipeline()
    pipeline.delay = 1.2
    plugin.pipeline_factory = lambda router: pipeline

    result = asyncio.run(
        plugin._tool_run("quantum computing", approved=True)
    )

    assert result["available"] is False
    assert result["decision"] == "timeout"


def test_status_reports_router_readiness():
    plugin = make_plugin()
    status = asyncio.run(plugin._tool_status())
    assert status["enabled"] is True
    assert status["router_attached"] is True
    assert status["router_ready"] is True
    assert status["available_backends"] == ["fake"]

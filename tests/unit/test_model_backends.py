"""Unit tests for selectable chat backends and the model_backends plugin."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from jarvis_one.platform.chat_backends import (
    ChatBackend,
    ChatBackendError,
    ChatBackendRegistry,
    KernelChatBackend,
    OllamaChatBackend,
    TransformersChatBackend,
)
from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.registry import PluginRegistry
from jarvis_one.plugins.model_backends.plugin import ModelBackendsPlugin


def make_context(**settings) -> PluginContext:
    return PluginContext(settings=settings, events=EventBus())


class FakeBackend(ChatBackend):
    name = "fake"
    kind = "test"

    def __init__(self, available: bool = True):
        self._available = available
        self.calls: list[str] = []

    async def status(self):
        return {
            "name": self.name,
            "kind": self.kind,
            "available": self._available,
            "reason": None if self._available else "offline",
            "local": True,
        }

    async def generate(self, prompt, *, system=None, temperature=0.7, max_tokens=512):
        if not self._available:
            raise ChatBackendError("offline")
        self.calls.append(prompt)
        return {
            "backend": self.name,
            "kind": self.kind,
            "model": "fake-model",
            "content": f"echo: {prompt}",
            "local": True,
        }


# ── registry ────────────────────────────────────────────────────────────────

def test_registry_status_and_generate():
    registry = ChatBackendRegistry()
    fake = FakeBackend()
    registry.register(fake)

    statuses = asyncio.run(registry.status())
    assert statuses[0]["name"] == "fake"
    assert statuses[0]["available"] is True

    result = asyncio.run(registry.generate("fake", "hello"))
    assert result["content"] == "echo: hello"
    assert fake.calls == ["hello"]

    with pytest.raises(ChatBackendError):
        asyncio.run(registry.generate("missing", "hello"))


def test_registry_isolates_status_failures():
    class BrokenBackend(FakeBackend):
        name = "broken"

        async def status(self):
            raise RuntimeError("boom")

    registry = ChatBackendRegistry()
    registry.register(BrokenBackend())
    statuses = asyncio.run(registry.status())
    assert statuses[0]["available"] is False
    assert "boom" in statuses[0]["reason"]


# ── built-in backends ───────────────────────────────────────────────────────

def test_transformers_backend_requires_local_directory(tmp_path):
    backend = TransformersChatBackend(name="legacy", model="x", path=str(tmp_path / "missing"))
    status = asyncio.run(backend.status())
    assert status["available"] is False
    assert "not found" in status["reason"]

    with pytest.raises(ChatBackendError):
        asyncio.run(backend.generate("hello"))


def test_kernel_backend_uses_attached_router():
    class Router:
        def generate(self, prompt, temperature=0.7, max_tokens=10):
            return f"router: {prompt}"

    backend = KernelChatBackend(models=Router())
    status = asyncio.run(backend.status())
    assert status["available"] is True
    result = asyncio.run(backend.generate("hi"))
    assert result["content"] == "router: hi"


def test_kernel_backend_reports_missing_router():
    status = asyncio.run(KernelChatBackend(models=None).status())
    assert status["available"] is False
    assert "not attached" in status["reason"]


def test_ollama_backend_offline_is_honest():
    backend = OllamaChatBackend(host="http://127.0.0.1:9", timeout=0.5)
    status = asyncio.run(backend.status())
    assert status["available"] is False
    assert status["reason"]
    with pytest.raises(ChatBackendError):
        asyncio.run(backend.generate("hello"))


def test_ollama_model_present_matching():
    backend = OllamaChatBackend(model="qwen2.5:3b")
    assert backend._model_present({"models": [{"name": "qwen2.5:3b"}]}) is True
    assert backend._model_present({"models": [{"model": "qwen2.5:3b"}]}) is True
    assert backend._model_present({"models": [{"name": "llama3:8b"}]}) is False
    assert backend._model_present({"models": []}) is False
    assert backend._model_present({}) is False
    assert backend._model_present(None) is False
    # A configured base name matches any pulled tag variant.
    base = OllamaChatBackend(model="qwen2.5")
    assert base._model_present({"models": [{"name": "qwen2.5:3b"}]}) is True


def test_ollama_generate_short_circuits_when_unavailable():
    backend = OllamaChatBackend(host="http://127.0.0.1:9", timeout=0.5)
    asyncio.run(backend.status())  # populate cache: unavailable, fresh check
    with pytest.raises(ChatBackendError, match=""):
        asyncio.run(backend.generate("hello"))


# ── plugin ──────────────────────────────────────────────────────────────────

def make_plugin(tmp_path: Path, **overrides) -> ModelBackendsPlugin:
    plugin = ModelBackendsPlugin()
    settings = {
        "model_backends": {
            "enabled": True,
            "default": "fake",
            "ollama": {"host": "http://127.0.0.1:9", "model": "none", "timeout": 0.5},
            "legacy": [],
            **overrides,
        }
    }
    asyncio.run(plugin.setup(make_context(**settings)))
    return plugin


def test_plugin_is_discovered():
    reg = PluginRegistry(make_context())
    discovered = reg.discover()
    assert "model_backends" in discovered
    assert isinstance(reg.plugins["model_backends"], ModelBackendsPlugin)


def test_plugin_tools_are_declared(tmp_path):
    plugin = make_plugin(tmp_path)
    assert {spec.name for spec in plugin.tools()} == {
        "models.backends",
        "models.generate",
        "models.status",
    }


def test_plugin_lists_backends_with_honest_status(tmp_path):
    plugin = make_plugin(tmp_path)
    listed = asyncio.run(plugin._tool_backends())
    names = {item["name"] for item in listed["backends"]}
    assert {"ollama", "kernel"}.issubset(names)
    ollama = next(item for item in listed["backends"] if item["name"] == "ollama")
    assert ollama["available"] is False


def test_plugin_generate_and_disabled_gate(tmp_path):
    plugin = make_plugin(tmp_path)
    fake = FakeBackend()
    plugin.registry.register(fake)

    result = asyncio.run(plugin._tool_generate("hello", backend="fake"))
    assert result["available"] is True
    assert result["content"] == "echo: hello"

    plugin.enabled = False
    blocked = asyncio.run(plugin._tool_generate("hello", backend="fake"))
    assert blocked["available"] is False
    assert blocked["decision"] == "disabled"


def test_plugin_reports_unknown_or_failing_backend(tmp_path):
    plugin = make_plugin(tmp_path)
    result = asyncio.run(plugin._tool_generate("hello", backend="nope"))
    assert result["available"] is False
    assert "unknown backend" in result["error"]

    plugin.registry.register(FakeBackend(available=False))
    offline = asyncio.run(plugin._tool_generate("hello", backend="fake"))
    assert offline["available"] is False
    assert "offline" in offline["error"]


def test_plugin_registers_configured_legacy_backends(tmp_path):
    plugin = make_plugin(
        tmp_path,
        legacy=[{"name": "dialogpt", "model": "x", "path": str(tmp_path / "missing")}],
    )
    assert plugin.registry.get("dialogpt") is not None
    status = asyncio.run(plugin.registry.get("dialogpt").status())
    assert status["available"] is False


def test_gateway_exposes_model_and_automation_routes():
    from jarvis_one.gateway.app import app

    paths = app.openapi()["paths"]
    for path in (
        "/api/models/backends",
        "/api/models/status",
        "/api/models/generate",
        "/api/automation/status",
        "/api/automation/arm",
        "/api/automation/disarm",
        "/api/automation/screenshot",
        "/api/automation/act",
        "/api/automation/run_plan",
        "/api/automation/windows",
    ):
        assert path in paths


def test_default_settings_omit_dead_ollama_stub():
    from jarvis_one.platform.model_router import ModelRouter
    from jarvis_one.platform.settings import load_settings

    settings = load_settings()
    reg = ChatBackendRegistry.from_settings(settings)
    router = ModelRouter(settings)
    assert "ollama" not in reg.names
    assert "ollama" not in router.preference
    assert router.default == "gguf-local"

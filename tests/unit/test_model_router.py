"""Unit tests for the kernel model router and its plugin integration."""

from __future__ import annotations

import asyncio

import pytest

from jarvis_one.platform.chat_backends import (
    ChatBackend,
    ChatBackendError,
    ChatBackendRegistry,
)
from jarvis_one.platform.events import EventBus
from jarvis_one.platform.model_router import ModelRouter, ModelRouterError
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.plugins.model_backends.plugin import ModelBackendsPlugin


class FakeBackend(ChatBackend):
    def __init__(self, name: str, *, available: bool = True) -> None:
        self.name = name
        self.kind = "test"
        self._available = available
        self.prompts: list[str] = []
        self.systems: list[str | None] = []
        self.max_tokens: list[int] = []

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
            raise ChatBackendError(f"{self.name} is offline")
        self.prompts.append(prompt)
        self.systems.append(system)
        self.max_tokens.append(max_tokens)
        return {
            "backend": self.name,
            "kind": self.kind,
            "model": f"{self.name}-model",
            "content": f"{self.name}: {prompt}",
            "local": True,
        }


def make_router(*backends: FakeBackend, default: str = "first", fallbacks=None) -> ModelRouter:
    registry = ChatBackendRegistry()
    for backend in backends:
        registry.register(backend)
    settings = {
        "model_backends": {
            "default": default,
            "fallbacks": fallbacks or [],
        }
    }
    return ModelRouter(settings, registry=registry)


# ── routing ─────────────────────────────────────────────────────────────────

def test_status_reports_preference_and_availability():
    router = make_router(FakeBackend("first"), FakeBackend("second", available=False))
    status = asyncio.run(router.status())
    assert status["ready"] is True
    assert status["available"] == ["first"]
    assert status["preference"] == ["first", "second"]
    assert status["router"] is True


def test_auto_routing_falls_back_to_next_backend():
    first = FakeBackend("first", available=False)
    second = FakeBackend("second")
    router = make_router(first, second, default="first")

    result = asyncio.run(router.generate("hello"))

    assert result["backend"] == "second"
    assert result["content"] == "second: hello"
    assert result["routing"]["selected"] == "second"
    assert result["routing"]["attempts"] == [
        {"backend": "first", "error": "first is offline"}
    ]


def test_explicit_backend_is_strict():
    first = FakeBackend("first")
    router = make_router(first, FakeBackend("second"), default="second")

    with pytest.raises(ModelRouterError) as exc_info:
        asyncio.run(router.generate("hello", backend="missing"))

    assert "unknown backend" in str(exc_info.value)
    assert exc_info.value.attempts[0]["backend"] == "missing"


def test_all_backends_offline_reports_every_attempt():
    router = make_router(
        FakeBackend("first", available=False),
        FakeBackend("second", available=False),
    )
    with pytest.raises(ModelRouterError) as exc_info:
        asyncio.run(router.generate("hello"))

    message = str(exc_info.value)
    assert "first is offline" in message
    assert "second is offline" in message
    assert len(exc_info.value.attempts) == 2


def test_empty_prompt_is_rejected():
    router = make_router(FakeBackend("first"))
    with pytest.raises(ModelRouterError, match="must not be empty"):
        asyncio.run(router.generate("   "))


def test_coding_backend_gets_minimum_generation_budget():
    backend = FakeBackend("gguf-coder")
    router = make_router(backend)

    asyncio.run(router.generate("write a module", backend="gguf-coder", max_tokens=128))

    assert backend.max_tokens == [2048]


def test_loaded_model_is_prioritized_for_warm_reuse():
    first = FakeBackend("first")
    second = FakeBackend("second")
    router = make_router(first, second, default="first")

    first_result = asyncio.run(router.generate("warm", backend="second"))
    second_result = asyncio.run(router.generate("reuse"))

    assert first_result["backend"] == "second"
    assert router.current_loaded_model() == "second"
    assert second_result["backend"] == "second"


# ── chat formatting ─────────────────────────────────────────────────────────

def test_chat_flattens_roles_and_system():
    backend = FakeBackend("first")
    router = make_router(backend)

    result = asyncio.run(
        router.chat(
            [
                {"role": "user", "content": "hi"},
                {"role": "assistant", "content": "hello"},
                {"role": "user", "content": "bye"},
            ],
            system="be brief",
        )
    )

    assert result["content"].startswith("first: ")
    assert backend.prompts == ["USER: hi\nASSISTANT: hello\nUSER: bye"]
    assert backend.systems == ["be brief"]


def test_chat_accepts_system_messages_in_history():
    backend = FakeBackend("first")
    router = make_router(backend)

    asyncio.run(
        router.chat(
            [
                {"role": "system", "content": "rule one"},
                {"role": "user", "content": "question"},
            ]
        )
    )

    assert backend.systems == ["rule one"]


def test_chat_silent_works_outside_an_event_loop():
    router = make_router(FakeBackend("first"))
    text = router.chat_silent(history=[{"role": "user", "content": "hello"}])
    assert text == "first: USER: hello"


def test_chat_silent_refuses_inside_running_loop():
    router = make_router(FakeBackend("first"))

    async def call():
        return router.chat_silent(history=[{"role": "user", "content": "hello"}])

    with pytest.raises(ModelRouterError, match="worker thread"):
        asyncio.run(call())


# ── plugin integration ──────────────────────────────────────────────────────

def test_plugin_reuses_attached_router_registry():
    router = make_router(FakeBackend("first"))
    plugin = ModelBackendsPlugin()
    context = PluginContext(
        settings={"model_backends": {"enabled": True, "default": "first"}},
        events=EventBus(),
        models=router,
    )
    asyncio.run(plugin.setup(context))

    assert plugin.router is router
    assert plugin.registry is router.registry
    assert plugin.default == "first"


def test_plugin_generate_uses_router_failover():
    router = make_router(FakeBackend("first", available=False), FakeBackend("second"), default="first")
    plugin = ModelBackendsPlugin()
    context = PluginContext(
        settings={"model_backends": {"enabled": True, "default": "first"}},
        events=EventBus(),
        models=router,
    )
    asyncio.run(plugin.setup(context))

    result = asyncio.run(plugin._tool_generate("hello"))

    assert result["available"] is True
    assert result["backend"] == "second"
    assert result["routing"]["attempts"][0]["backend"] == "first"


def test_plugin_reports_router_failure_honestly():
    router = make_router(FakeBackend("first", available=False), default="first")
    plugin = ModelBackendsPlugin()
    context = PluginContext(
        settings={"model_backends": {"enabled": True, "default": "first"}},
        events=EventBus(),
        models=router,
    )
    asyncio.run(plugin.setup(context))

    result = asyncio.run(plugin._tool_generate("hello"))

    assert result["available"] is False
    assert "no chat backend available" in result["error"]
    assert result["attempts"][0]["backend"] == "first"

"""Ollama structured-output tests.

Structure tests run entirely against an httpx MockTransport (no network):
the handler answers GET /api/tags (so status() reports available) and
captures/answers POST /api/chat. One live smoke test at the end runs against
a real Ollama server and skips itself when Ollama/model is unavailable.
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from jarvis_one.platform.chat_backends import (
    ChatBackend,
    ChatBackendError,
    ChatBackendRegistry,
    OllamaChatBackend,
    _json_schema_errors,
    _validate_json_content,
)
from jarvis_one.platform.model_router import ModelRouter

CITY_SCHEMA = {
    "type": "object",
    "properties": {
        "city": {"type": "string"},
        "country": {"type": "string"},
    },
    "required": ["city", "country"],
}


class _MockOllama:
    """httpx handler: tags probe + captured chat requests."""

    def __init__(self, content: str):
        self.content = content
        self.requests: list[httpx.Request] = []
        self.chat_payloads: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen2.5:3b"}]})
        if request.url.path == "/api/chat":
            self.chat_payloads.append(json.loads(request.content))
            return httpx.Response(
                200,
                json={
                    "model": "qwen2.5:3b",
                    "message": {"role": "assistant", "content": self.content},
                },
            )
        return httpx.Response(404, json={"error": "unknown path"})


def _mock_backend(content: str) -> tuple[OllamaChatBackend, _MockOllama]:
    mock = _MockOllama(content)
    backend = OllamaChatBackend(
        host="http://ollama.test",
        model="qwen2.5:3b",
        timeout=10.0,
        _transport=httpx.MockTransport(mock.handler),
    )
    return backend, mock


# ── happy path / payload shape ──────────────────────────────────────────────

def test_structured_generate_sends_format_schema_and_returns_parsed():
    backend, mock = _mock_backend(json.dumps({"city": "Paris", "country": "France"}))

    result = asyncio.run(
        backend.generate("capital of France?", temperature=0, json_schema=CITY_SCHEMA)
    )

    assert result["parsed"] == {"city": "Paris", "country": "France"}
    assert json.loads(result["content"]) == result["parsed"]
    assert result["backend"] == "ollama"
    assert len(mock.chat_payloads) == 1
    payload = mock.chat_payloads[0]
    assert payload["format"] == CITY_SCHEMA
    assert payload["model"] == "qwen2.5:3b"
    assert payload["stream"] is False
    assert payload["messages"][-1] == {"role": "user", "content": "capital of France?"}
    assert payload["options"] == {"temperature": 0, "num_predict": 512}


def test_generate_without_schema_sends_no_format_and_no_parsed():
    backend, mock = _mock_backend("plain reply")

    result = asyncio.run(backend.generate("hello"))

    assert result["content"] == "plain reply"
    assert "parsed" not in result
    assert "format" not in mock.chat_payloads[0]


# ── invalid structured output -> ChatBackendError with reason ───────────────

def test_structured_invalid_json_raises():
    backend, _ = _mock_backend("not json {")
    with pytest.raises(ChatBackendError, match="not valid JSON"):
        asyncio.run(backend.generate("capital?", json_schema=CITY_SCHEMA))


def test_structured_missing_required_key_raises():
    backend, _ = _mock_backend(json.dumps({"city": "Paris"}))
    with pytest.raises(ChatBackendError, match=r"missing required key 'country'"):
        asyncio.run(backend.generate("capital?", json_schema=CITY_SCHEMA))


def test_structured_type_mismatch_raises():
    backend, _ = _mock_backend(json.dumps({"city": 123, "country": "France"}))
    with pytest.raises(ChatBackendError, match=r"\$\.city: expected type string"):
        asyncio.run(backend.generate("capital?", json_schema=CITY_SCHEMA))


def test_structured_enum_mismatch_raises():
    schema = {
        "type": "object",
        "properties": {"country": {"type": "string", "enum": ["France"]}},
        "required": ["country"],
    }
    backend, _ = _mock_backend(json.dumps({"country": "Germany"}))
    with pytest.raises(ChatBackendError, match="not in enum"):
        asyncio.run(backend.generate("capital?", json_schema=schema))


def test_json_schema_must_be_an_object():
    backend, _ = _mock_backend("{}")
    with pytest.raises(ChatBackendError, match="json_schema must be an object"):
        asyncio.run(backend.generate("capital?", json_schema="city,country"))


# ── validator unit checks (eval-style subset) ───────────────────────────────

def test_validator_nested_required_and_items():
    schema = {
        "type": "object",
        "properties": {
            "place": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
            },
            "tags": {"type": "array", "items": {"type": "integer"}},
        },
        "required": ["place"],
    }
    assert _json_schema_errors({"place": {"name": "x"}, "tags": [1, 2]}, schema) == []
    errors = _json_schema_errors({"place": {}, "tags": [1, "two", True]}, schema)
    assert any("missing required key 'name'" in e for e in errors)
    assert any("$.tags[1]: expected type integer" in e for e in errors)
    # bool is not an integer (bool is an int subclass — must be excluded).
    assert any("$.tags[2]: expected type integer" in e for e in errors)


def test_validator_type_list_and_unknown_keywords():
    assert _json_schema_errors(None, {"type": ["string", "null"]}) == []
    assert _json_schema_errors("x", {"type": ["string", "null"]}) == []
    assert _json_schema_errors(3, {"type": ["string", "null"]})
    # Unknown keywords are ignored on purpose (format is authoritative).
    assert _json_schema_errors("x", {"type": "string", "minLength": 99}) == []


def test_validate_json_content_returns_parsed_and_raises_with_reason():
    parsed = _validate_json_content('{"city": "Paris", "country": "France"}', CITY_SCHEMA)
    assert parsed["city"] == "Paris"
    with pytest.raises(ChatBackendError, match="not valid JSON"):
        _validate_json_content("{bad", CITY_SCHEMA)


# ── unreachable host: honest error shape (short-circuit via status) ─────────

def test_unreachable_host_structured_error_shape():
    backend = OllamaChatBackend(host="http://127.0.0.1:9", model="qwen2.5:3b", timeout=0.5)
    status = asyncio.run(backend.status())
    assert status["available"] is False
    assert status["reason"]  # concrete reason, never empty
    assert "127.0.0.1:9" in status["reason"]  # names the host that was tried

    with pytest.raises(ChatBackendError) as exc_info:
        asyncio.run(backend.generate("capital?", json_schema=CITY_SCHEMA))
    # generate() short-circuits on the cached-down status, so the error is
    # exactly the status reason (no second connect attempt, no "generated").
    assert str(exc_info.value) == status["reason"]
    assert status["host"] == "http://127.0.0.1:9"
    assert status["model"] == "qwen2.5:3b"


# ── registry / router pass-through ──────────────────────────────────────────

class _SchemaAwareFake(ChatBackend):
    name = "schema-fake"
    kind = "test"

    def __init__(self) -> None:
        self.seen_schema = "unset"

    async def status(self):
        return {"name": self.name, "kind": self.kind, "available": True, "reason": None, "local": True}

    async def generate(self, prompt, *, system=None, temperature=0.7, max_tokens=512, json_schema=None):
        self.seen_schema = json_schema
        content = (
            json.dumps({"city": "Paris", "country": "France"})
            if json_schema is not None
            else f"echo: {prompt}"
        )
        return {
            "backend": self.name,
            "kind": self.kind,
            "model": "fake-model",
            "content": content,
            "local": True,
        }


class _LegacyFake(ChatBackend):
    """Backend whose generate() predates json_schema (no such kwarg)."""

    name = "legacy-fake"
    kind = "test"

    async def status(self):
        return {"name": self.name, "kind": self.kind, "available": True, "reason": None, "local": True}

    async def generate(self, prompt, *, system=None, temperature=0.7, max_tokens=512):
        return {
            "backend": self.name,
            "kind": self.kind,
            "model": "fake-model",
            "content": f"echo: {prompt}",
            "local": True,
        }


def _router_with(backend: ChatBackend) -> ModelRouter:
    registry = ChatBackendRegistry()
    registry.register(backend)
    settings = {"model_backends": {"default": backend.name, "fallbacks": []}}
    return ModelRouter(settings, registry=registry)


def test_router_generate_passes_json_schema_through():
    fake = _SchemaAwareFake()
    router = _router_with(fake)

    result = asyncio.run(router.generate("capital?", backend="schema-fake", json_schema=CITY_SCHEMA))

    assert fake.seen_schema == CITY_SCHEMA
    assert json.loads(result["content"]) == {"city": "Paris", "country": "France"}
    assert result["routing"]["selected"] == "schema-fake"


def test_router_chat_passes_json_schema_through():
    fake = _SchemaAwareFake()
    router = _router_with(fake)

    asyncio.run(
        router.chat(
            [{"role": "user", "content": "capital?"}],
            backend="schema-fake",
            json_schema=CITY_SCHEMA,
        )
    )

    assert fake.seen_schema == CITY_SCHEMA


def test_router_to_mock_ollama_end_to_end():
    backend, mock = _mock_backend(json.dumps({"city": "Paris", "country": "France"}))
    router = _router_with(backend)

    result = asyncio.run(
        router.generate("capital of France?", backend="ollama", json_schema=CITY_SCHEMA)
    )

    assert result["parsed"] == {"city": "Paris", "country": "France"}
    assert mock.chat_payloads[0]["format"] == CITY_SCHEMA


def test_registry_rejects_schema_for_backend_without_support():
    registry = ChatBackendRegistry()
    registry.register(_LegacyFake())

    # Without a schema the legacy backend still works (back-compat).
    plain = asyncio.run(registry.generate("legacy-fake", "hello"))
    assert plain["content"] == "echo: hello"

    # With a schema it must fail honestly instead of silently dropping it.
    with pytest.raises(ChatBackendError, match="does not support json_schema"):
        asyncio.run(registry.generate("legacy-fake", "hello", json_schema=CITY_SCHEMA))


# ── live smoke (skip-if-ollama-down) ────────────────────────────────────────

def test_live_ollama_structured_smoke():
    backend = OllamaChatBackend(
        host="http://127.0.0.1:11434", model="qwen2.5:3b", timeout=120.0
    )
    status = asyncio.run(backend.status())
    if not status["available"]:
        pytest.skip(f"Ollama/qwen2.5:3b unavailable: {status['reason']}")

    result = asyncio.run(
        backend.generate(
            "What is the capital of France? Respond with the city and its country.",
            temperature=0,
            max_tokens=128,
            json_schema=CITY_SCHEMA,
        )
    )

    parsed = result["parsed"]
    assert set(parsed) == {"city", "country"}
    assert isinstance(parsed["city"], str) and parsed["city"].strip()
    assert isinstance(parsed["country"], str) and parsed["country"].strip()
    assert json.loads(result["content"]) == parsed

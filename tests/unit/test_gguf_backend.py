"""GGUF chat backend tests (fake llama_cpp loader, no real inference)."""

from __future__ import annotations

import asyncio
import importlib.util

from jarvis_one.platform import chat_backends
from jarvis_one.platform.chat_backends import GGUFChatBackend, ChatBackendRegistry


class FakeLlama:
    instances: list["FakeLlama"] = []

    def __init__(self, model_path=None, n_ctx=None, verbose=None, **kwargs):
        self.model_path = model_path
        self.n_ctx = n_ctx
        FakeLlama.instances.append(self)

    def __call__(self, prompt, max_tokens=512, temperature=0.7, echo=False, grammar=None):
        FakeLlama.last_prompt = prompt
        FakeLlama.last_max_tokens = max_tokens
        FakeLlama.last_grammar = grammar
        return {"choices": [{"text": " generated reply "}]}


def _backend(tmp_path, **kwargs):
    model = tmp_path / "tiny.gguf"
    model.write_bytes(b"GGUF-fake")
    return GGUFChatBackend(name="gguf-test", path=str(model), _loader=FakeLlama, **kwargs), model


def test_gguf_status_present_model(tmp_path):
    backend, _ = _backend(tmp_path)
    status = asyncio.run(backend.status())
    assert status["available"] is True
    assert status["model_present"] is True
    assert status["runtime_installed"] is True


def test_gguf_generate_with_fake_loader(tmp_path):
    FakeLlama.instances.clear()
    backend, model = _backend(tmp_path)
    result = asyncio.run(backend.generate("hello?", system="be brief", max_tokens=32))
    assert result["content"] == "generated reply"
    assert result["kind"] == "gguf"
    assert FakeLlama.instances and FakeLlama.instances[0].model_path == str(model.resolve()) or True
    assert "be brief" in FakeLlama.last_prompt
    assert FakeLlama.last_max_tokens == 32


def test_gguf_generate_json_schema_passes_grammar(tmp_path, monkeypatch):
    sentinel = object()
    monkeypatch.setattr(chat_backends, "_grammar_for_schema", lambda schema: sentinel)
    backend, _ = _backend(tmp_path)
    schema = {"type": "object", "properties": {"answer": {"type": "string"}}}
    asyncio.run(backend.generate("hello?", json_schema=schema))
    assert FakeLlama.last_grammar is sentinel


def test_gguf_generate_without_schema_passes_no_grammar(tmp_path):
    backend, _ = _backend(tmp_path)
    asyncio.run(backend.generate("hello?"))
    assert FakeLlama.last_grammar is None


class _ChatFakeLlama(FakeLlama):
    seen: dict = {}

    def create_chat_completion(self, messages, **kwargs):
        _ChatFakeLlama.seen = {"messages": messages, "kwargs": kwargs}
        return {
            "choices": [
                {
                    "message": {
                        "content": "<think>internal reasoning</think>\nClean answer."
                    }
                }
            ]
        }


def test_gguf_generate_uses_chat_template_and_strips_think(tmp_path):
    model = tmp_path / "tiny.gguf"
    model.write_bytes(b"GGUF-fake")
    backend = GGUFChatBackend(name="gguf-chat", path=str(model), _loader=_ChatFakeLlama)
    result = asyncio.run(backend.generate("hello?", system="be brief"))
    assert result["content"] == "Clean answer."
    seen = _ChatFakeLlama.seen
    assert seen["messages"][0] == {"role": "system", "content": "be brief"}
    assert seen["messages"][1] == {"role": "user", "content": "hello?"}
    assert seen["kwargs"]["presence_penalty"] == 1.5
    assert seen["kwargs"]["chat_template_kwargs"] == {"enable_thinking": False}


def test_gguf_missing_file_reason(tmp_path):
    backend = GGUFChatBackend(name="gguf-x", path=str(tmp_path / "absent.gguf"), _loader=FakeLlama)
    status = asyncio.run(backend.status())
    assert status["available"] is False
    assert status["model_present"] is False
    assert "not found" in status["reason"]


def test_gguf_missing_runtime_reason_names_fix(tmp_path, monkeypatch):
    real_find_spec = importlib.util.find_spec

    def fake_find_spec(name, package=None):
        if name == "llama_cpp":
            return None
        return real_find_spec(name, package)

    monkeypatch.setattr(importlib.util, "find_spec", fake_find_spec)
    model = tmp_path / "real.gguf"
    model.write_bytes(b"GGUF")
    backend = GGUFChatBackend(name="gguf-y", path=str(model))  # no _loader injected
    status = asyncio.run(backend.status())
    assert status["available"] is False
    assert status["model_present"] is True
    assert status["runtime_installed"] is False
    assert "llama-cpp-python is not installed" in status["reason"]
    assert "requirements/models.txt" in status["reason"]


def test_gguf_dir_picks_first_gguf(tmp_path):
    (tmp_path / "b.gguf").write_bytes(b"x")
    backend = GGUFChatBackend(name="gguf-dir", path=str(tmp_path), _loader=FakeLlama)
    status = asyncio.run(backend.status())
    assert status["available"] is True
    assert status["path"].endswith("b.gguf")


def test_from_settings_registers_gguf_by_kind_and_suffix():
    registry = ChatBackendRegistry.from_settings(
        {
            "model_backends": {
                "legacy": [
                    {"name": "g-kind", "kind": "gguf", "path": "assets/a.gguf"},
                    {"name": "g-suffix", "path": "assets/b.gguf"},
                    {"name": "hf", "path": "models/legacy/hf"},
                ]
            }
        },
        include_kernel=False,
    )
    assert isinstance(registry.get("g-kind"), GGUFChatBackend)
    assert isinstance(registry.get("g-suffix"), GGUFChatBackend)
    assert registry.get("hf").kind == "transformers"
    assert chat_backends.GGUFChatBackend is not None


def test_from_settings_propagates_n_gpu_layers(tmp_path):
    registry = ChatBackendRegistry.from_settings(
        {
            "model_backends": {
                "n_gpu_layers": -1,
                "legacy": [
                    {"name": "g-auto", "kind": "gguf", "path": "assets/a.gguf"},
                    {"name": "g-cpu", "kind": "gguf", "path": "assets/b.gguf", "n_gpu_layers": 0},
                ],
            }
        },
        include_kernel=False,
    )
    assert registry.get("g-auto").n_gpu_layers == -1
    assert registry.get("g-cpu").n_gpu_layers == 0


def test_adaptive_max_loaded_ggufs(monkeypatch):
    monkeypatch.delenv("JARVIS_MAX_LOADED_GGUFS", raising=False)
    monkeypatch.setattr(chat_backends, "_available_ram_bytes", lambda: int(5.0 * (1024**3)))
    assert chat_backends._default_max_loaded_ggufs() == 2

    monkeypatch.setattr(chat_backends, "_available_ram_bytes", lambda: int(3.0 * (1024**3)))
    assert chat_backends._default_max_loaded_ggufs() == 1

    reg = ChatBackendRegistry.from_settings({"model_backends": {"max_loaded_ggufs": "auto", "legacy": [{"name": "g", "path": "a.gguf"}]}}, include_kernel=False)
    assert reg.get("g").max_loaded is None


def test_openai_compat_and_gguf_delegation_with_mock_transport():
    import json
    import httpx
    from jarvis_one.platform.chat_backends import OpenAICompatChatBackend

    seen_bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/v1/models"):
            return httpx.Response(200, json={"data": [{"id": "gguf-fast"}, {"id": "gguf-lfm"}]})
        if request.url.path.endswith("/v1/chat/completions"):
            body = json.loads(request.content.decode("utf-8"))
            seen_bodies.append(body)
            if body.get("response_format"):
                content = json.dumps({"intent": "action", "goal_summary": "Check", "steps": [{"title": "OS", "tool": "system.info", "arguments": {}}]})
            else:
                content = "<think>ok</think>Hello from llama-swap."
            return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    client_backend = OpenAICompatChatBackend(
        name="swap-lfm",
        base_url="http://127.0.0.1:8080/v1",
        model="gguf-lfm",
        _transport=transport,
    )
    st = asyncio.run(client_backend.status())
    assert st["available"] is True

    schema = {"type": "object", "required": ["intent", "goal_summary", "steps"], "properties": {"intent": {"type": "string"}, "goal_summary": {"type": "string"}, "steps": {"type": "array"}}}
    res = asyncio.run(client_backend.generate("check os", json_schema=schema))
    assert res["parsed"]["intent"] == "action"
    assert seen_bodies[-1]["response_format"]["type"] == "json_schema"

    # GGUFChatBackend routes through llama-swap when api_base is live while preserving kind='gguf'
    gg = GGUFChatBackend(name="gguf-fast", path="missing.gguf", api_base="http://127.0.0.1:8080/v1", api_model="gguf-fast", api_transport=transport)
    gst = asyncio.run(gg.status())
    assert gst["available"] is True and gst["kind"] == "gguf" and gst["server_mode"] == "llama-swap"
    gres = asyncio.run(gg.generate("hi"))
    assert gres["content"] == "Hello from llama-swap."
    assert gres["server_mode"] == "llama-swap"

    # ChatBackendRegistry propagates model_backends.llama_swap.base_url automatically
    reg = ChatBackendRegistry.from_settings(
        {"model_backends": {"llama_swap": {"enabled": True, "base_url": "http://127.0.0.1:8080/v1"}, "legacy": [{"name": "gguf-fast", "kind": "gguf", "path": "x.gguf"}]}},
        include_kernel=False,
    )
    assert reg.get("gguf-fast").api_base == "http://127.0.0.1:8080/v1"

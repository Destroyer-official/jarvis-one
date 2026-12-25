"""Transformer compatibility shim used by the local embedder."""

from __future__ import annotations

from types import SimpleNamespace

import torch

from jarvis_one.memory.embedding_compat import (
    _get_extended_attention_mask,
    install_transformers_compat,
)


class _FakeModel:
    def __init__(self, is_decoder: bool = False) -> None:
        self.config = SimpleNamespace(is_decoder=is_decoder)
        self.dtype = torch.float32


def test_encoder_mask_shape_and_values():
    mask = torch.tensor([[1, 1, 0]], dtype=torch.long)
    out = _get_extended_attention_mask(_FakeModel(), mask)
    assert out.shape == (1, 1, 1, 3)
    assert out[0, 0, 0, 0] == 0
    assert out[0, 0, 0, 2] < -1e30


def test_decoder_mask_is_causal():
    mask = torch.ones((1, 3), dtype=torch.long)
    out = _get_extended_attention_mask(_FakeModel(is_decoder=True), mask, (1, 3))
    assert out.shape == (1, 1, 3, 3)
    # Future positions are masked; the diagonal is allowed.
    assert out[0, 0, 0, 1] < -1e30
    assert out[0, 0, 1, 0] == 0


def test_install_is_idempotent():
    from transformers import PreTrainedModel

    install_transformers_compat()
    assert hasattr(PreTrainedModel, "get_extended_attention_mask")
    install_transformers_compat()  # second call is a no-op
    assert hasattr(PreTrainedModel, "get_extended_attention_mask")


def test_llama_swap_embedder_client_is_reused(monkeypatch, tmp_path):
    import jarvis_one.memory.embedding_compat as compat

    calls = []
    base_url = f"http://127.0.0.1:18089/{tmp_path.name}/v1"
    monkeypatch.setenv("JARVIS_EMBEDDER_MODE", "auto")
    monkeypatch.setenv("JARVIS_LLAMA_SWAP_URL", base_url)
    monkeypatch.setattr(
        compat,
        "_llama_swap_embedder_ready",
        lambda url, model: calls.append((url, model)) or True,
    )

    first = compat.load_sentence_transformer(tmp_path / "first")
    second = compat.load_sentence_transformer(tmp_path / "second")

    assert first is second
    assert calls == [(base_url, "embedder")]


def test_llama_swap_readiness_accepts_a_slow_local_response(monkeypatch):
    import json
    import urllib.request

    import jarvis_one.memory.embedding_compat as compat

    class _Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        @staticmethod
        def read():
            return json.dumps({"data": [{"id": "embedder"}]}).encode("utf-8")

    def fake_urlopen(_url, *, timeout):
        if timeout < 1.0:
            raise TimeoutError("simulated local-service delay")
        return _Response()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    assert compat._llama_swap_embedder_ready("http://127.0.0.1:8080/v1") is True


def test_auto_mode_returns_lazy_http_client_with_base_url_even_when_unready(monkeypatch, tmp_path):
    import jarvis_one.memory.embedding_compat as compat

    base_url = f"http://127.0.0.1:18090/{tmp_path.name}/v1"
    monkeypatch.setenv("JARVIS_EMBEDDER_MODE", "auto")
    monkeypatch.setattr(compat, "_llama_swap_embedder_ready", lambda *_args, **_kwargs: False)

    client = compat.load_sentence_transformer(tmp_path / "unused", base_url=base_url)

    assert isinstance(client, compat.LlamaSwapEmbeddingClient)
    assert client.base_url == base_url.rstrip("/")

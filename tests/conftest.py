"""Shared pytest fixtures.

The test suite must be deterministic on a developer/operator machine where
the real gateway token is configured in the environment (for example after
enabling the WhatsApp bridge, which requires ``JARVIS_GATEWAY_TOKEN``). Tests
that want a token set it explicitly (``monkeypatch.setenv`` or their own
module fixture); every test session starts with the token variables cleared.
"""

from __future__ import annotations

import os

import pytest

_GATEWAY_TOKEN_ENV = (
    "JARVIS_GATEWAY_TOKEN",
    "JARVIS__GATEWAY__AUTH_TOKEN",
)


@pytest.fixture(scope="session", autouse=True)
def _clear_gateway_token_env() -> None:
    saved = {name: os.environ.pop(name) for name in _GATEWAY_TOKEN_ENV if name in os.environ}
    try:
        yield
    finally:
        os.environ.update(saved)


@pytest.fixture(autouse=True)
def _isolate_llama_swap_embeddings(monkeypatch, request) -> None:
    """Keep regular tests independent of model-server latency and local weights."""
    if (
        request.module.__name__.endswith(".test_embedding_compat")
        or os.environ.get("JARVIS_RUN_LIVE_EMBEDDINGS") == "1"
    ):
        return

    import hashlib

    import numpy as np

    from jarvis_one.memory import embedding_compat

    def encode(_client, sentences, **kwargs):
        is_single = isinstance(sentences, str)
        batch = [sentences] if is_single else [str(item or "") for item in sentences]
        vectors = np.zeros((len(batch), 768), dtype=np.float32)
        for row, text in enumerate(batch):
            for token in str(text).casefold().split():
                digest = hashlib.sha256(token.encode("utf-8")).digest()
                index = int.from_bytes(digest[:4], "little") % vectors.shape[1]
                vectors[row, index] += 1.0
        if kwargs.get("normalize_embeddings") and len(vectors):
            norms = np.linalg.norm(vectors, axis=1, keepdims=True)
            vectors /= np.maximum(norms, 1e-12)
        return vectors[0] if is_single else vectors

    monkeypatch.setenv("JARVIS_EMBEDDER_MODE", "llama-swap")
    monkeypatch.setattr(embedding_compat, "_llama_swap_embedder_ready", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(embedding_compat.LlamaSwapEmbeddingClient, "encode", encode)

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

"""
Compatibility shim for local embedding models.

`models/jarvis/memory_embedder` ships custom `trust_remote_code` modelling files
that were written for an older Transformers release. They call
`self.get_extended_attention_mask(...)`, which newer Transformers removed from
`PreTrainedModel`, so encoding raises:

    AttributeError: 'NomicBertModel' object has no attribute
    'get_extended_attention_mask'

The model is local and must keep working offline, so install the standard BERT
implementation on the base class before loading it. This only adds a missing
method; it does not replace an existing one.
"""

from __future__ import annotations

from typing import Any

import torch

_COMPAT_ATTR = "_jarvis_extended_attention_mask"


def _get_extended_attention_mask(
    self: Any,
    attention_mask: torch.Tensor,
    input_shape: tuple[int, int] | None = None,
    device: torch.device | None = None,
    dtype: torch.dtype | None = None,
) -> torch.Tensor:
    """Standard masked-attention helper for encoder/decoder models."""
    if attention_mask.dim() == 3:
        extended_attention_mask = attention_mask[:, None, :, :]
    elif attention_mask.dim() == 2:
        is_decoder = bool(getattr(self.config, "is_decoder", False))
        if is_decoder:
            batch_size, seq_length = input_shape or attention_mask.shape
            seq_ids = torch.arange(seq_length, device=attention_mask.device)
            causal_mask = seq_ids[None, None, :].repeat(batch_size, seq_length, 1) <= seq_ids[None, :, None]
            causal_mask = causal_mask.to(attention_mask.dtype)

            if causal_mask.shape[1] < attention_mask.shape[1]:
                prefix_seq_len = attention_mask.shape[1] - causal_mask.shape[1]
                causal_mask = torch.cat(
                    [
                        torch.ones(
                            (batch_size, seq_length, prefix_seq_len),
                            device=causal_mask.device,
                            dtype=causal_mask.dtype,
                        ),
                        causal_mask,
                    ],
                    axis=-1,
                )

            extended_attention_mask = causal_mask[:, None, :, :] * attention_mask[:, None, None, :]
        else:
            extended_attention_mask = attention_mask[:, None, None, :]
    else:
        raise ValueError(
            f"Wrong shape for attention_mask (shape {attention_mask.shape}); expected 2D or 3D"
        )

    target_dtype = dtype or getattr(self, "dtype", torch.float32)
    extended_attention_mask = extended_attention_mask.to(dtype=target_dtype)
    return (1.0 - extended_attention_mask) * torch.finfo(target_dtype).min


def install_transformers_compat() -> bool:
    """Add the removed helper to `PreTrainedModel`; return True if added."""
    from transformers import PreTrainedModel

    if hasattr(PreTrainedModel, "get_extended_attention_mask"):
        return False
    setattr(PreTrainedModel, "get_extended_attention_mask", _get_extended_attention_mask)
    setattr(PreTrainedModel, _COMPAT_ATTR, True)
    return True


_MODEL_CACHE_LOCK = None


def _cache_lock():
    global _MODEL_CACHE_LOCK
    if _MODEL_CACHE_LOCK is None:
        import threading

        _MODEL_CACHE_LOCK = threading.Lock()
    return _MODEL_CACHE_LOCK


_EMBEDDER_CACHE: dict[str, Any] = {}


def load_sentence_transformer(model_path: str | Any, **kwargs: Any):
    """Load a local sentence-transformers model with the compatibility shim and process cache."""
    from pathlib import Path
    from sentence_transformers import SentenceTransformer

    install_transformers_compat()
    resolved = str(model_path)
    try:
        resolved = str(Path(resolved).resolve())
    except OSError:
        pass
    # Reuse cached embedder when callers only pass standard loading flags
    if set(kwargs.keys()) <= {"trust_remote_code"}:
        with _cache_lock():
            cached = _EMBEDDER_CACHE.get(resolved)
            if cached is not None:
                return cached
            model = SentenceTransformer(str(model_path), **kwargs)
            _EMBEDDER_CACHE[resolved] = model
            return model
    return SentenceTransformer(str(model_path), **kwargs)

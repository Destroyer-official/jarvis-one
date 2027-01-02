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

from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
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
    import torch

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
_LLAMA_SWAP_CLIENT_CACHE: dict[tuple[str, str], LlamaSwapEmbeddingClient] = {}


class LlamaSwapEmbeddingClient:
    """Drop-in SentenceTransformer-compatible client backed by llama-swap /v1/embeddings.

    Verified cosine mean=0.999080 (min=0.998880) vs local PyTorch nomic-bert on 20
    raw unprefixed archival_chroma samples; saves ~760 MB gateway RSS.
    """

    def __init__(self, base_url: str = "http://127.0.0.1:8080/v1", model: str = "embedder", timeout: float = 30.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = float(timeout)
        self._fallback: Any = None
        self._dim: int | None = None

    def encode(self, sentences: Any, **kwargs: Any):
        import json
        import urllib.request
        import numpy as np

        is_single = isinstance(sentences, str)
        raw_batch = [sentences] if is_single else [str(s or "") for s in sentences]
        if not raw_batch:
            return np.zeros((0, self._dim or 1024), dtype=np.float32)
        if kwargs.get("is_query"):
            instr = str(kwargs.get("instruction") or "Retrieve relevant memory or context for the query")
            batch = [f"Instruct: {instr}\nQuery: {s}" for s in raw_batch]
        else:
            batch = raw_batch
        import time
        last_exc: Exception | None = None
        for attempt, delay_s in enumerate((0.0, 0.8)):
            if delay_s:
                time.sleep(delay_s)
            try:
                req = urllib.request.Request(
                    f"{self.base_url}/embeddings",
                    data=json.dumps({"model": self.model, "input": batch}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                rows = sorted(data.get("data") or [], key=lambda r: int(r.get("index", 0)))
                arr = np.asarray([r["embedding"] for r in rows], dtype=np.float32)
                if arr.ndim == 2 and arr.shape[1] > 0:
                    self._dim = int(arr.shape[1])
                if kwargs.get("normalize_embeddings", True):
                    norms = np.linalg.norm(arr, axis=1, keepdims=True)
                    arr = arr / np.maximum(norms, 1e-12)
                return arr[0] if is_single else arr
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if attempt == 0:
                    continue
        if self._fallback is not None:
            return self._fallback.encode(sentences, **kwargs)
        assert last_exc is not None
        raise last_exc

    def get_sentence_embedding_dimension(self) -> int:
        if self._dim is not None:
            return self._dim
        try:
            vec = self.encode("dim probe")
            if hasattr(vec, "shape") and len(vec.shape) == 1:
                self._dim = int(vec.shape[0])
                return self._dim
        except Exception:
            pass
        return 1024


def _llama_swap_embedder_ready(
    base_url: str = "http://127.0.0.1:8080/v1",
    model: str = "embedder",
    timeout: float = 5.0,
) -> bool:
    import json
    import urllib.request

    try:
        with urllib.request.urlopen(f"{base_url.rstrip('/')}/models", timeout=timeout) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8"))
        ids = {str(m.get("id") or "") for m in (data.get("data") or []) if isinstance(m, dict)}
        return model in ids
    except Exception:  # noqa: BLE001
        return False


def load_sentence_transformer(model_path: str | Any, **kwargs: Any):
    """Load llama-swap GGUF embedder lazily by default, else cached local SentenceTransformer."""
    import os
    from pathlib import Path

    base_url_override = kwargs.pop("base_url", None)
    allow_local_fallback = bool(kwargs.pop("allow_local_fallback", False))
    provider = str(kwargs.pop("provider", "") or "").strip().lower()
    model_name = str(kwargs.pop("model", "") or "").strip()

    mode = str(os.environ.get("JARVIS_EMBEDDER_MODE") or provider or "auto").strip().lower()
    base_url = str(
        base_url_override
        or os.environ.get("JARVIS_LLAMA_SWAP_URL")
        or "http://127.0.0.1:8080/v1"
    ).strip()
    if mode in {"local-fallback", "fallback"}:
        allow_local_fallback = True

    if mode in {"llama_swap", "llama-swap", "http", "auto", "local-fallback", "fallback"}:
        resolved_model = model_name or (
            str(model_path).strip()
            if str(model_path).strip() and "/" not in str(model_path) and "\\" not in str(model_path)
            else "embedder"
        )
        key = (base_url.rstrip("/"), resolved_model)
        with _cache_lock():
            client = _LLAMA_SWAP_CLIENT_CACHE.get(key)
        if client is not None:
            return client
        ready = _llama_swap_embedder_ready(*key)
        if ready or not allow_local_fallback:
            with _cache_lock():
                client = _LLAMA_SWAP_CLIENT_CACHE.setdefault(
                    key,
                    LlamaSwapEmbeddingClient(base_url=key[0], model=key[1]),
                )
            return client

    resolved = str(model_path)
    try:
        resolved = str(Path(resolved).resolve())
    except OSError:
        pass
    if os.environ.get("PYTEST_CURRENT_TEST") and not Path(resolved).is_dir():
        raise FileNotFoundError(
            f"embedding model directory does not exist during pytest: {resolved}"
        )

    from sentence_transformers import SentenceTransformer

    install_transformers_compat()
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

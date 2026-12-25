"""
Memory rerank plugin — local cross-encoder reranking + hybrid retrieval.

Real local inference only: scores come from a Sentence-Transformers
``CrossEncoder`` loaded lazily (on first use) from a weights directory that
already exists on disk — by default
``models/reranker/qwen3-reranker-0.6b`` (Qwen/Qwen3-Reranker-0.6B,
Apache-2.0), falling back to ``models/reranker/bge-reranker-v2-m3``
(BAAI/bge-reranker-v2-m3) when that is what is present. The model is never
downloaded unless ``memory_rerank.allow_model_download`` is explicitly set.

Tools
-----
``rerank.rank``
    Cross-encoder scores for ``(query, text)`` pairs, sorted descending.
``rerank.hybrid``
    Reciprocal-rank fusion of a caller-supplied dense ranking with a lexical
    ranking computed here (pure-Python BM25-Okapi over the provided texts),
    then cross-encoder reranking of the fused top-N. Accepts texts+ids as
    inputs so it composes with any retriever — it does not touch the memory
    tiers directly.
``rerank.status``
    Report model path / availability without loading anything.

When the model or its dependencies are missing, tools degrade honestly:
``{"available": False, "reason": <why>, ...}`` — ``rank`` returns no results;
``hybrid`` still returns the (real, computed) fusion stage, clearly labelled,
with ``reranked: False``.
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import re
import threading
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from jarvis_one.platform.paths import MODELS_DIR, local_model_dir
from jarvis_one.platform.plugin import JarvisPlugin, PluginContext, ToolSpec

logger = logging.getLogger("jarvis_one.plugins.memory_rerank")

DEFAULT_MODEL_DIR = MODELS_DIR / "reranker" / "qwen3-reranker-0.6b"
FALLBACK_MODEL_DIR = MODELS_DIR / "reranker" / "bge-reranker-v2-m3"
HUB_MODEL_ID = "Qwen/Qwen3-Reranker-0.6B"
FALLBACK_HUB_MODEL_ID = "BAAI/bge-reranker-v2-m3"

DEFAULT_RRF_K = 60
BM25_K1 = 1.5
BM25_B = 0.75
BM25_EPSILON = 0.25

_TOKEN_RE = re.compile(r"[^\W_]+", flags=re.UNICODE)


# ── lexical (BM25-Okapi) helpers — pure python, no dependencies ─────────────


def tokenize(text: str) -> list[str]:
    """Lowercase alphanumeric tokenisation shared by the lexical scorer."""
    return _TOKEN_RE.findall(text.lower())


def bm25_scores(
    query: str,
    texts: Sequence[str],
    *,
    k1: float = BM25_K1,
    b: float = BM25_B,
    epsilon: float = BM25_EPSILON,
) -> list[float]:
    """BM25-Okapi scores of *texts* for *query*, computed from scratch.

    Corpus statistics (document frequencies, average document length) come
    from *texts* itself — nothing is precomputed or faked. IDF values that
    go negative (terms in more than half the corpus) are floored to
    ``epsilon * mean(positive idfs)``, mirroring ``rank_bm25.BM25Okapi``.
    Documents sharing no query term score exactly 0.0.
    """
    docs = [tokenize(t) for t in texts]
    n_docs = len(docs)
    if n_docs == 0:
        return []
    avgdl = sum(len(d) for d in docs) / n_docs
    if avgdl == 0:
        return [0.0] * n_docs

    doc_freq: Counter[str] = Counter()
    term_freqs: list[Counter[str]] = []
    for doc in docs:
        tf = Counter(doc)
        term_freqs.append(tf)
        doc_freq.update(tf.keys())

    raw_idf: dict[str, float] = {}
    for term, n in doc_freq.items():
        raw_idf[term] = math.log(n_docs - n + 0.5) - math.log(n + 0.5)
    positives = [v for v in raw_idf.values() if v > 0]
    floor = epsilon * (sum(positives) / len(positives)) if positives else 0.0
    idf = {term: (v if v > 0 else floor) for term, v in raw_idf.items()}

    query_terms = set(tokenize(query))
    scores: list[float] = []
    for doc, tf in zip(docs, term_freqs):
        dl = len(doc)
        norm = k1 * (1.0 - b + b * dl / avgdl)
        score = 0.0
        for term in query_terms:
            f = tf.get(term, 0)
            if f:
                score += idf.get(term, 0.0) * (f * (k1 + 1.0) / (f + norm))
        scores.append(score)
    return scores


def reciprocal_rank_fusion(
    ranked_id_lists: Sequence[Sequence[Any]],
    *,
    k: int = DEFAULT_RRF_K,
) -> list[dict[str, Any]]:
    """Reciprocal-rank fusion of several ranked id lists.

    Returns ``[{"id": ..., "rrf_score": float, "ranks": [rank|None, ...]}]``
    sorted by fused score descending (ties keep first-seen order, which is
    the order of the input lists). Ranks are 1-based positions in each list.
    """
    fused: dict[Any, dict[str, Any]] = {}
    order: dict[Any, int] = {}
    for list_idx, id_list in enumerate(ranked_id_lists):
        seen_in_list: set[Any] = set()
        for rank, doc_id in enumerate(id_list, start=1):
            if doc_id in seen_in_list:
                continue
            seen_in_list.add(doc_id)
            entry = fused.get(doc_id)
            if entry is None:
                entry = {
                    "id": doc_id,
                    "rrf_score": 0.0,
                    "ranks": [None] * len(ranked_id_lists),
                }
                fused[doc_id] = entry
                order[doc_id] = len(order)
            entry["rrf_score"] += 1.0 / (k + rank)
            entry["ranks"][list_idx] = rank
    return sorted(
        fused.values(), key=lambda e: (-e["rrf_score"], order[e["id"]])
    )


# ── entry normalisation for hybrid inputs ───────────────────────────────────


def _entry_id_text(entry: Any) -> tuple[Any, str]:
    """Extract (id, text) from a dict / pair / object with id+text attrs."""
    if isinstance(entry, dict):
        doc_id = entry.get("id", entry.get("doc_id", entry.get("corpus_id")))
        text = entry.get("text", entry.get("content", entry.get("document", "")))
        return doc_id, str(text)
    if isinstance(entry, (list, tuple)) and len(entry) == 2:
        return entry[0], str(entry[1])
    doc_id = getattr(entry, "id", None)
    text = getattr(entry, "text", getattr(entry, "content", ""))
    return doc_id, str(text)


def _normalize_entries(
    entries: Sequence[Any], *, source: str
) -> list[tuple[Any, str]]:
    """Normalise caller entries to (id, text) pairs, assigning ids if absent."""
    out: list[tuple[Any, str]] = []
    for i, entry in enumerate(entries):
        doc_id, text = _entry_id_text(entry)
        if doc_id is None:
            doc_id = f"{source}:{i}"
        out.append((doc_id, text))
    return out


def _looks_complete(path: Path) -> bool:
    """True when *path* is a usable local model dir (config + weights)."""
    if not (path.is_dir() and (path / "config.json").exists()):
        return False
    return any(path.glob("*.safetensors")) or any(path.glob("*.bin"))


def _default_cross_encoder_factory(model_path: str, *, device: Optional[str], max_length: Optional[int]):
    """Real factory: lazily import sentence-transformers and load the model."""
    import torch  # noqa: PLC0415 - optional/heavy dep
    from sentence_transformers import CrossEncoder  # noqa: PLC0415 - optional/heavy dep

    kwargs: dict[str, Any] = {"local_files_only": True, "trust_remote_code": False}
    if device:
        kwargs["device"] = device
    if max_length:
        kwargs["max_length"] = int(max_length)
    # Emulated bfloat16 on pre-AVX512 CPUs (e.g. Zen+) is ~6x slower than float32.
    if (device or "").lower() != "cuda" and not torch.cuda.is_available():
        kwargs["model_kwargs"] = {"dtype": torch.float32}
    return CrossEncoder(model_path, **kwargs)


# ── plugin ──────────────────────────────────────────────────────────────────


class MemoryRerankPlugin(JarvisPlugin):
    """Cross-encoder reranking exposed as ``rerank.*`` tools.

    ``cross_encoder`` may be injected (tests use a fake with a compatible
    ``predict(pairs, ...)`` method); otherwise the real model loads lazily
    from disk on first use via ``_cross_encoder_factory``.
    """

    name = "memory_rerank"
    version = "1.0.0"
    capabilities = ("memory", "reranking", "retrieval")

    def __init__(
        self,
        cross_encoder: Any = None,
        model_path: Optional[str] = None,
    ) -> None:
        self._cross_encoder = cross_encoder
        self._cross_encoder_factory: Callable[..., Any] = _default_cross_encoder_factory
        self._load_error: Optional[str] = None
        self._load_lock = threading.Lock()
        self._ctx: Optional[PluginContext] = None
        # config (populated in setup; sane defaults for direct use in tests)
        self.model_path: Optional[str] = model_path
        self.device: Optional[str] = None
        self.max_length: Optional[int] = 512
        self.batch_size: int = 4
        self.allow_model_download: bool = False
        self.default_top_n: int = 10
        self.api_base: Optional[str] = None
        self.api_model: str = "reranker"
        self.api_timeout: float = 30.0
        self.api_only: bool = False
        self._api_last_check: float = 0.0
        self._api_available: bool = False
        self._api_client: Any = None

    # ── lifecycle ──────────────────────────────────────────────────────

    async def setup(self, context: PluginContext) -> None:
        """Read config and resolve the model path. Loads nothing."""
        self._ctx = context
        settings = context.settings or {}
        cfg = dict(settings.get("memory_rerank") or settings.get("rerank") or {})
        if not cfg and isinstance(settings.get("memory"), dict):
            cfg = dict(settings["memory"].get("reranker") or {})

        env_path = os.environ.get("JARVIS_RERANKER_MODEL")
        configured = cfg.get("model_path") or cfg.get("model") or env_path
        self.model_path = str(configured) if configured else None
        self.device = str(cfg["device"]) if cfg.get("device") else None
        self.max_length = max(1, int(cfg.get("max_length") or 512))
        self.batch_size = max(1, int(cfg.get("batch_size", 4)))
        self.allow_model_download = bool(cfg.get("allow_model_download", False))
        self.default_top_n = int(cfg.get("default_top_n", 10))
        swap_cfg = dict((settings.get("model_backends") or {}).get("llama_swap") or {})
        env_swap = (os.environ.get("JARVIS_LLAMA_SWAP_URL") or "").strip()
        if cfg.get("api_base"):
            self.api_base = str(cfg["api_base"])
        elif swap_cfg.get("enabled") or env_swap:
            self.api_base = env_swap or str(swap_cfg.get("base_url") or "http://127.0.0.1:8080/v1")
        if cfg.get("api_model"):
            self.api_model = str(cfg["api_model"])
        self.api_timeout = float(cfg.get("api_timeout", self.api_timeout))
        mem_cfg = settings.get("memory") if isinstance(settings.get("memory"), dict) else {}
        rerank_provider = str(cfg.get("provider") or mem_cfg.get("rerank_provider") or "").strip().lower()
        self.api_only = rerank_provider in {"llama_swap", "llama-swap", "http"}
        if self.api_only and not self.api_base:
            self.api_base = env_swap or str(swap_cfg.get("base_url") or "http://127.0.0.1:8080/v1")
        logger.info(
            "memory_rerank ready (lazy): model=%s device=%s api_base=%s downloads=%s",
            self.resolved_model_path(),
            self.device or "auto",
            self.api_base or "local-in-process",
            "allowed" if self.allow_model_download else "local-only",
        )

    def unload(self) -> bool:
        """Release the loaded cross-encoder to free CPU/UMA memory."""
        import gc  # noqa: PLC0415

        with self._load_lock:
            had = self._cross_encoder is not None
            old = self._cross_encoder
            self._cross_encoder = None
            del old
        if had:
            gc.collect()
            logger.info("Unloaded reranker model to free RAM")
        return had

    async def teardown(self) -> None:
        self.unload()
        self._load_error = None

    # ── model resolution / lazy loading ────────────────────────────────

    def resolved_model_path(self) -> Optional[str]:
        """Local dir to load from, a hub id (only if downloads allowed), or None."""
        if self.model_path:
            candidate = Path(str(self.model_path))
            if _looks_complete(candidate):
                return str(candidate)
            if candidate.is_dir():
                return None  # explicitly configured but incomplete -> honest unavailable
            # Not an existing directory: treat as a hub id only when allowed.
            return str(self.model_path) if self.allow_model_download else None
        local = local_model_dir(DEFAULT_MODEL_DIR, FALLBACK_MODEL_DIR)
        if local is not None and _looks_complete(local):
            return str(local)
        return HUB_MODEL_ID if self.allow_model_download else None

    def _unavailable_reason(self) -> str:
        if self._load_error:
            return self._load_error
        return (
            f"reranker model not found locally (looked in {DEFAULT_MODEL_DIR} and "
            f"{FALLBACK_MODEL_DIR}); download it with huggingface_hub "
            f"snapshot_download('{HUB_MODEL_ID}') or set "
            "memory_rerank.allow_model_download=true / JARVIS_RERANKER_MODEL"
        )

    def _get_sync_api_client(self):
        import httpx  # noqa: PLC0415

        if self._api_client is None or getattr(self._api_client, "is_closed", False):
            self._api_client = httpx.Client(
                timeout=self.api_timeout,
                limits=httpx.Limits(max_connections=8, max_keepalive_connections=4, keepalive_expiry=120.0),
            )
        return self._api_client

    def _probe_api(self) -> bool:
        import time as _time  # noqa: PLC0415

        if self._cross_encoder_factory is not _default_cross_encoder_factory:
            return False
        if self._cross_encoder is not None and not self.api_base:
            return False
        api_base = self.api_base
        if api_base is None and self._ctx is None:
            env_swap = (os.environ.get("JARVIS_LLAMA_SWAP_URL") or "").strip()
            if env_swap:
                api_base = env_swap
                self.api_base = env_swap
        if not api_base:
            return False
        if _time.time() - self._api_last_check <= 5.0:
            return self._api_available
        try:
            client = self._get_sync_api_client()
            resp = client.get(api_base.rstrip("/") + "/models", timeout=1.5)
            if resp.status_code == 200:
                ids = [str(item.get("id") or "") for item in (resp.json().get("data") or []) if isinstance(item, dict)]
                self._api_available = (not ids) or (self.api_model in ids)
            else:
                self._api_available = False
        except Exception:  # noqa: BLE001
            self._api_available = False
        self._api_last_check = _time.time()
        return self._api_available

    def _predict_scores_api(self, query: str, texts: Sequence[str]) -> Optional[list[float]]:
        if not self._probe_api():
            return None
        try:
            client = self._get_sync_api_client()
            resp = client.post(
                str(self.api_base).rstrip("/") + "/rerank",
                json={"model": self.api_model, "query": query, "documents": [str(t) for t in texts]},
            )
            resp.raise_for_status()
            data = resp.json()
            scores = [0.0] * len(texts)
            for item in data.get("results") or []:
                idx = int(item.get("index", -1))
                if 0 <= idx < len(scores):
                    scores[idx] = float(item.get("relevance_score", item.get("score", 0.0)))
            if self._cross_encoder is not None:
                self.unload()
            return scores
        except Exception as exc:  # noqa: BLE001
            self._api_last_check = 0.0
            logger.warning("llama-swap rerank call failed (%s); falling back to local CrossEncoder", exc)
            return None

    def _ensure_model(self) -> bool:
        """Load the cross-encoder on first use. Returns True when usable."""
        if self._probe_api():
            return True
        if self.api_only:
            self._load_error = "llama-swap /v1/rerank unavailable (api_only=true; CPU CrossEncoder disabled)"
            return False
        if self._cross_encoder is not None:
            return True
        with self._load_lock:
            if self._cross_encoder is not None:
                return True
            try:
                path = self.resolved_model_path()
                if path is None:
                    self._load_error = self._unavailable_reason()
                    return False
                if self._cross_encoder_factory is _default_cross_encoder_factory:
                    try:
                        from jarvis_one.platform.chat_backends import register_external_model, release_loaded_ggufs  # noqa: PLC0415

                        register_external_model(self)
                        release_loaded_ggufs()
                    except Exception:  # noqa: BLE001
                        pass
                self._cross_encoder = self._cross_encoder_factory(
                    path, device=self.device, max_length=self.max_length
                )
                self._load_error = None
                logger.info("Reranker loaded: %s (device=%s)", path, self.device or "auto")
                return True
            except ImportError as exc:
                self._load_error = (
                    f"sentence-transformers is not installed ({exc}); "
                    "install the core requirements to enable reranking"
                )
            except Exception as exc:  # noqa: BLE001 - degrade honestly, never raise
                self._load_error = f"reranker model load failed: {exc}"
            logger.warning("Reranker unavailable: %s", self._load_error)
            self._cross_encoder = None
            return False

    def _predict_scores(self, query: str, texts: Sequence[str]) -> list[float]:
        """Raw cross-encoder scores for (query, text) pairs. Prefers llama-swap /rerank when live."""
        api_scores = self._predict_scores_api(query, texts)
        if api_scores is not None:
            return api_scores
        if self._cross_encoder is None:
            raise RuntimeError("Rerank API failed and no local cross-encoder is loaded")
        pairs = [(query, text) for text in texts]
        raw = self._cross_encoder.predict(
            pairs, batch_size=self.batch_size, show_progress_bar=False
        )
        return [float(s) for s in raw]

    # ── core sync API (also used by the async tools) ───────────────────

    def rank_sync(
        self,
        query: str,
        texts: Sequence[str],
        top_n: Optional[int] = None,
        ids: Optional[Sequence[Any]] = None,
    ) -> dict[str, Any]:
        """Score *texts* against *query* with the cross-encoder, best first."""
        texts = [str(t) for t in texts]
        if ids is not None and len(ids) != len(texts):
            raise ValueError(f"ids length {len(ids)} does not match texts length {len(texts)}")
        doc_ids: list[Any] = list(ids) if ids is not None else list(range(len(texts)))
        if not texts:
            return self._result(available=True, reason=None, results=[])
        if not str(query).strip():
            return self._result(
                available=False, reason="query is empty", results=[]
            )
        if not self._ensure_model():
            return self._result(
                available=False, reason=self._load_error or self._unavailable_reason(), results=[]
            )
        scores = self._predict_scores(query, texts)
        ranked = [
            {"id": doc_id, "index": i, "text": text, "score": scores[i]}
            for i, (doc_id, text) in enumerate(zip(doc_ids, texts))
        ]
        ranked.sort(key=lambda r: -r["score"])
        if top_n is not None:
            ranked = ranked[: max(0, int(top_n))]
        return self._result(available=True, reason=None, results=ranked)

    def hybrid_sync(
        self,
        query: str,
        dense_results: Optional[Sequence[Any]] = None,
        candidates: Optional[Sequence[Any]] = None,
        *,
        top_n: Optional[int] = None,
        fusion_top_n: Optional[int] = None,
        rrf_k: int = DEFAULT_RRF_K,
    ) -> dict[str, Any]:
        """Fuse dense + BM25 rankings (RRF), then cross-encoder rerank top-N.

        ``dense_results`` are in dense rank order (best first); each entry is
        ``{"id": ..., "text": ..., "score": ...}`` (``doc_id``/``content``
        and ``(id, text)`` pairs also accepted). ``candidates`` optionally
        adds more ``{"id","text"}`` entries to the pool the BM25 corpus
        statistics are computed over. The dense list alone is a valid pool.
        """
        top_n = self.default_top_n if top_n is None else int(top_n)
        dense = _normalize_entries(list(dense_results or []), source="dense")
        extra = _normalize_entries(list(candidates or []), source="candidate")

        # Union pool keyed by id; dense wins on text, first occurrence wins rank.
        pool_text: dict[Any, str] = {}
        dense_rank: dict[Any, int] = {}
        for rank, (doc_id, text) in enumerate(dense, start=1):
            if doc_id not in pool_text:
                pool_text[doc_id] = text
                dense_rank[doc_id] = rank
        for doc_id, text in extra:
            pool_text.setdefault(doc_id, text)

        doc_ids = list(pool_text.keys())
        texts = [pool_text[d] for d in doc_ids]
        fused: list[dict[str, Any]] = []
        if doc_ids and str(query).strip():
            lexical_scores = bm25_scores(query, texts)
            lexical_ranked = [
                doc_ids[i]
                for i in sorted(range(len(doc_ids)), key=lambda i: -lexical_scores[i])
                if lexical_scores[i] > 0
            ]
            lexical_rank: dict[Any, int] = {
                d: r for r, d in enumerate(lexical_ranked, start=1)
            }
            lexical_score = dict(zip(doc_ids, lexical_scores))
            dense_ranked = [d for d, _ in dense if d in pool_text]
            fusion = reciprocal_rank_fusion([dense_ranked, lexical_ranked], k=rrf_k)
            for entry in fusion:
                doc_id = entry["id"]
                fused.append(
                    {
                        "id": doc_id,
                        "text": pool_text[doc_id],
                        "rrf_score": entry["rrf_score"],
                        "dense_rank": dense_rank.get(doc_id),
                        "bm25_rank": lexical_rank.get(doc_id),
                        "bm25_score": lexical_score.get(doc_id, 0.0),
                    }
                )

        if fusion_top_n is None:
            fusion_top_n = min(len(fused), max(top_n * 5, top_n))
        to_rerank = fused[: max(0, int(fusion_top_n))]

        if not to_rerank:
            return self._result(
                available=True, reason=None, results=[], reranked=False, fused=[]
            )
        if not self._ensure_model():
            # Honest degradation: the fusion stage above is real computed
            # output, but no cross-encoder scores exist without the model.
            return self._result(
                available=False,
                reason=self._load_error or self._unavailable_reason(),
                results=self._finalize(to_rerank, scores=None)[:top_n],
                reranked=False,
                fused=fused,
            )
        scores = self._predict_scores(query, [c["text"] for c in to_rerank])
        results = self._finalize(to_rerank, scores=scores)
        results.sort(key=lambda r: -r["score"])
        return self._result(
            available=True,
            reason=None,
            results=results[:top_n],
            reranked=True,
            fused=fused,
        )

    @staticmethod
    def _finalize(
        candidates: list[dict[str, Any]], *, scores: Optional[list[float]]
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for i, cand in enumerate(candidates):
            out.append(
                {
                    "id": cand["id"],
                    "text": cand["text"],
                    "score": (scores[i] if scores is not None else None),
                    "rrf_score": cand["rrf_score"],
                    "dense_rank": cand["dense_rank"],
                    "bm25_rank": cand["bm25_rank"],
                    "bm25_score": cand["bm25_score"],
                    "fusion_rank": i + 1,
                }
            )
        return out

    def _result(
        self,
        *,
        available: bool,
        reason: Optional[str],
        results: list[dict[str, Any]],
        reranked: Optional[bool] = None,
        fused: Optional[list[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "available": available,
            "reason": reason,
            "model_path": self.resolved_model_path(),
            "model_loaded": self._cross_encoder is not None,
            "results": results,
        }
        if reranked is not None:
            payload["reranked"] = reranked
        if fused is not None:
            payload["fused"] = fused
        return payload

    def model_status(self) -> dict[str, Any]:
        """Status without loading the model (cheap to call anywhere)."""
        path = self.resolved_model_path()
        api_ok = self._probe_api()
        available = api_ok or (path is not None) or (self._cross_encoder is not None)
        return {
            "plugin": self.name,
            "available": available,
            "reason": None if available else self._unavailable_reason(),
            "model_path": path,
            "model_loaded": self._cross_encoder is not None,
            "api_base": self.api_base,
            "api_model": self.api_model if api_ok else None,
            "device": self.device or "auto",
            "batch_size": self.batch_size,
            "load_error": self._load_error,
            "default_model_dir": str(DEFAULT_MODEL_DIR),
            "fallback_model_dir": str(FALLBACK_MODEL_DIR),
        }

    # ── tools ──────────────────────────────────────────────────────────

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name="rerank.rank",
                description=(
                    "Rerank texts for a query with the local cross-encoder "
                    "(Qwen3-Reranker-0.6B by default) and return real scores, "
                    "best first. Loads the model lazily on first call."
                ),
                handler=self._tool_rank,
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Query to rank against"},
                        "texts": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Candidate texts to score",
                        },
                        "ids": {
                            "type": "array",
                            "description": "Optional caller ids parallel to texts",
                        },
                        "top_n": {
                            "type": "integer",
                            "description": "Max results to return (default: all)",
                        },
                    },
                    "required": ["query", "texts"],
                },
                safety="safe",
                category="memory",
            ),
            ToolSpec(
                name="rerank.hybrid",
                description=(
                    "Hybrid retrieval: reciprocal-rank fusion of a dense "
                    "ranking (dense_results, best first, each {id, text}) with "
                    "a BM25 lexical ranking computed over the provided texts, "
                    "then cross-encoder reranking of the fused top-N."
                ),
                handler=self._tool_hybrid,
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "dense_results": {
                            "type": "array",
                            "description": "Dense hits in rank order: [{id, text, score?}]",
                        },
                        "candidates": {
                            "type": "array",
                            "description": "Optional extra [{id, text}] pool for BM25",
                        },
                        "texts": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Alternative to dense_results: parallel to ids",
                        },
                        "ids": {
                            "type": "array",
                            "description": "Optional ids parallel to texts",
                        },
                        "top_n": {
                            "type": "integer",
                            "description": "Final result count (default: plugin default_top_n)",
                        },
                        "fusion_top_n": {
                            "type": "integer",
                            "description": "Fused candidates sent to the reranker (default: 5x top_n)",
                        },
                        "rrf_k": {"type": "integer", "description": "RRF constant (default 60)"},
                    },
                    "required": ["query"],
                },
                safety="safe",
                category="memory",
            ),
            ToolSpec(
                name="rerank.status",
                description="Report reranker model path/availability without loading it.",
                handler=self._tool_status,
                parameters={"type": "object", "properties": {}, "required": []},
                safety="safe",
                category="memory",
            ),
        ]

    async def _tool_rank(
        self,
        query: str,
        texts: Sequence[str],
        top_n: Optional[int] = None,
        ids: Optional[Sequence[Any]] = None,
    ) -> dict[str, Any]:
        try:
            loop = asyncio.get_running_loop()
            return await loop.run_in_executor(
                None, lambda: self.rank_sync(query, texts, top_n=top_n, ids=ids)
            )
        except ValueError as exc:
            return self._result(available=False, reason=str(exc), results=[])
        except Exception as exc:  # noqa: BLE001 - tool layer must not raise
            logger.exception("rerank.rank failed")
            return self._result(
                available=False, reason=f"reranking failed: {exc}", results=[]
            )

    async def _tool_hybrid(
        self,
        query: str,
        dense_results: Optional[Sequence[Any]] = None,
        candidates: Optional[Sequence[Any]] = None,
        texts: Optional[Sequence[str]] = None,
        ids: Optional[Sequence[Any]] = None,
        top_n: Optional[int] = None,
        fusion_top_n: Optional[int] = None,
        rrf_k: int = DEFAULT_RRF_K,
    ) -> dict[str, Any]:
        if dense_results is None and texts is not None:
            if ids is not None and len(ids) != len(texts):
                return self._result(
                    available=False,
                    reason=f"ids length {len(ids)} does not match texts length {len(texts)}",
                    results=[],
                    reranked=False,
                    fused=[],
                )
            dense_results = [
                {"id": (ids[i] if ids is not None else i), "text": t}
                for i, t in enumerate(texts)
            ]
        try:
            loop = asyncio.get_running_loop()
            return await loop.run_in_executor(
                None,
                lambda: self.hybrid_sync(
                    query,
                    dense_results,
                    candidates,
                    top_n=top_n,
                    fusion_top_n=fusion_top_n,
                    rrf_k=int(rrf_k),
                ),
            )
        except Exception as exc:  # noqa: BLE001 - tool layer must not raise
            logger.exception("rerank.hybrid failed")
            return self._result(
                available=False,
                reason=f"hybrid retrieval failed: {exc}",
                results=[],
                reranked=False,
                fused=[],
            )

    async def _tool_status(self) -> dict[str, Any]:
        return self.model_status()


# Export the plugin class for discovery
Plugin = MemoryRerankPlugin

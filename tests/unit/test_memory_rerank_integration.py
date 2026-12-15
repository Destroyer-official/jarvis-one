"""
Integration tests for settings-gated cross-encoder reranking in MemoryAPI.

Covered paths:
  * config defaults/coercion (``memory.rerank_enabled`` default False,
    ``rerank_top_n``, ``rerank_overfetch``);
  * disabled path — dense order preserved, ``rerank_applied: False`` with
    reason recorded in items / ``last_recall_result`` / ``health()``, no
    fabricated scores;
  * missing-model fallback — dense order preserved, honest reason, real
    BM25 scores, ``rerank_score`` stays None;
  * success path wiring (fake CrossEncoder injected into the plugin seam
    — no model load) incl. ``hybrid_recall(dense_results=...)``;
  * REAL-model test (slow/integration, skipped only when the local
    Qwen3-Reranker weights are absent — they are present in this repo):
    crafted memories in a temp data dir (scripts/eval memory-suite style)
    whose dense order (newest first) differs from the cross-encoder order,
    proving recall order changes correctly with real scores.

A module-scoped MemoryAPI is reused (construction loads local embedders,
so building one per test is slow and memory-hungry on this machine);
tests toggle rerank config/plugin via ``monkeypatch`` (restored after
each test), use unique session ids, and assert stats by delta — the same
pattern as test_memory_api_failures.py.
"""

from __future__ import annotations

import math
import uuid

import pytest

from jarvis_one.platform.memory_api import (
    MemoryAPI,
    MemoryItem,
    _cfg_bool,
    _cfg_float,
    _cfg_int,
)
from jarvis_one.plugins.memory_rerank.plugin import (
    DEFAULT_MODEL_DIR,
    FALLBACK_MODEL_DIR,
    MemoryRerankPlugin,
    _looks_complete,
)

# Crafted texts (oldest -> newest insertion). All contain the query phrase
# so the episodic LIKE tier retrieves every one; the dense order is newest
# first (timestamp desc, equal relevance), the reverse of relevance.
QUERY = "database migration"
TEXT_A = (  # most relevant to the query, stored FIRST (dense rank last)
    "database migration plan: migrate PostgreSQL to the new cluster with "
    "zero downtime, detailed steps, checklist and rollback strategy for "
    "the database migration"
)
TEXT_B = (
    "database migration was mentioned in passing while discussing lunch "
    "recipes, holiday plans and the weather forecast"
)
TEXT_C = (  # stored LAST (dense rank first), least relevant
    "database migration: these two words appear in an otherwise unrelated "
    "note about rain, umbrellas and weekend travel plans"
)

_REAL_MODEL_DIR = (
    DEFAULT_MODEL_DIR
    if _looks_complete(DEFAULT_MODEL_DIR)
    else FALLBACK_MODEL_DIR
    if _looks_complete(FALLBACK_MODEL_DIR)
    else None
)


@pytest.fixture(scope="module")
def api(tmp_path_factory) -> MemoryAPI:
    tmp = tmp_path_factory.mktemp("jarvis_mem_rerank_")
    # No rerank keys: exercises the defaults (disabled / top_n unset / 3x).
    return MemoryAPI({"memory": {"persist_directory": str(tmp)}})


def _session(tag: str) -> str:
    return f"{tag}-{uuid.uuid4().hex[:8]}"


def _store_crafted(api: MemoryAPI, session: str) -> dict[str, str]:
    """Store A, B, C in that order; return label -> memory_id."""
    return {
        "A": api.remember(session, TEXT_A, "ack"),
        "B": api.remember(session, TEXT_B, "ack"),
        "C": api.remember(session, TEXT_C, "ack"),
    }


def _stats(api: MemoryAPI) -> dict:
    return dict(api.health()["stats"])


def _enable_fake_rerank(api: MemoryAPI, monkeypatch, **overrides) -> None:
    monkeypatch.setattr(api, "_rerank_enabled", True)
    monkeypatch.setattr(api, "_rerank_model_path", None)
    monkeypatch.setattr(api, "_rerank_top_n", overrides.get("rerank_top_n", None))
    monkeypatch.setattr(api, "_rerank_overfetch", overrides.get("rerank_overfetch", 3.0))
    monkeypatch.setattr(
        api, "_rerank_plugin", MemoryRerankPlugin(cross_encoder=_SubstringCrossEncoder())
    )


class _SubstringCrossEncoder:
    """Fake CrossEncoder seam: score by distinctive substrings (no model)."""

    def predict(self, pairs, batch_size=32, show_progress_bar=False, **kwargs):
        scores = []
        for _query, text in pairs:
            if "checklist" in text:
                scores.append(9.0)  # A
            elif "rain, umbrellas" in text:
                scores.append(5.0)  # C
            elif "cooking" in text or "lunch recipes" in text:
                scores.append(1.0)  # B
            else:
                scores.append(0.0)
        return scores


# ── config ─────────────────────────────────────────────────────────────────


def test_rerank_config_defaults_off(api):
    # Module fixture was built with no rerank keys in settings.
    assert api.rerank_enabled is False
    assert api.rerank_top_n is None
    assert api.rerank_overfetch == 3.0

    health = api.health()
    assert health["rerank"]["enabled"] is False
    assert health["rerank"]["top_n"] is None
    assert health["rerank"]["overfetch"] == 3.0
    assert "last_recall" in health
    assert health["last_recall"]["rerank_enabled"] is False


def test_rerank_config_helpers_coerce():
    assert _cfg_bool(True) is True
    assert _cfg_bool("true") is True
    assert _cfg_bool("yes") is True
    assert _cfg_bool("false") is False
    assert _cfg_bool(None, False) is False
    assert _cfg_bool("garbage", True) is True  # falls back to default
    assert _cfg_int(2) == 2
    assert _cfg_int("3") == 3
    assert _cfg_int("nope", None) is None
    assert _cfg_int(None, 5) == 5
    assert _cfg_float(3, 3.0) == 3.0
    assert _cfg_float(2.5, 3.0) == 2.5
    assert _cfg_float("nope", 3.0) == 3.0


# ── disabled path (default) ────────────────────────────────────────────────


def test_disabled_path_preserves_dense_order_and_records_reason(api, monkeypatch):
    monkeypatch.setattr(api, "_rerank_enabled", False)
    session = _session("rerank-disabled")
    ids = _store_crafted(api, session)
    before = _stats(api)

    results = api.recall(session, QUERY, top_k=3, tier="episodic")

    # Dense order: newest first (C, B, A) — exactly the pre-rerank behaviour.
    assert [r.id for r in results] == [ids["C"], ids["B"], ids["A"]]
    for item in results:
        assert item.rerank_score is None  # never faked
        assert item.bm25_score is None
        assert item.metadata["rerank_applied"] is False
        assert "disabled" in item.metadata["rerank_reason"]
        assert item.metadata["rerank_score"] is None

    last = api.last_recall_result
    assert last["rerank_enabled"] is False
    assert last["rerank_applied"] is False
    assert "disabled" in last["reason"]
    assert last["candidate_count"] >= 3
    assert last["returned_count"] == 3

    health = api.health()
    assert health["last_recall"] == last
    assert health["rerank"]["enabled"] is False
    after = _stats(api)
    assert after["reranked_recalls"] == before["reranked_recalls"]
    assert after["rerank_fallbacks"] == before["rerank_fallbacks"]


# ── missing-model fallback ─────────────────────────────────────────────────


def test_missing_model_fallback_dense_order_no_fake_scores(api, monkeypatch, tmp_path):
    monkeypatch.setattr(api, "_rerank_enabled", True)
    monkeypatch.setattr(api, "_rerank_model_path", str(tmp_path / "no-such-reranker-model"))
    monkeypatch.setattr(api, "_rerank_plugin", None)  # force (re)construction with bad path
    session = _session("rerank-missing")
    ids = _store_crafted(api, session)
    before = _stats(api)

    results = api.recall(session, QUERY, top_k=3, tier="episodic")

    # Falls back to dense order unchanged (newest first).
    assert [r.id for r in results] == [ids["C"], ids["B"], ids["A"]]
    for item in results:
        assert item.rerank_score is None  # no model -> no score, ever
        assert item.metadata["rerank_applied"] is False
        assert "unavailable" in item.metadata["rerank_reason"]
        # BM25 is real computed output over the pool, even on fallback.
        assert isinstance(item.bm25_score, float) and math.isfinite(item.bm25_score)
    assert any((r.bm25_score or 0.0) > 0 for r in results)

    last = api.last_recall_result
    assert last["rerank_enabled"] is True
    assert last["rerank_applied"] is False
    assert "not found locally" in last["reason"] or "unavailable" in last["reason"]
    assert last["model_path"] is None
    assert last["candidate_count"] == 3
    assert last["returned_count"] == 3
    assert last["bm25_applied"] is True

    health = api.health()
    assert health["last_recall"]["rerank_applied"] is False
    assert health["rerank"]["available"] is False
    assert health["rerank"]["model_path"] is None
    after = _stats(api)
    assert after["rerank_fallbacks"] == before["rerank_fallbacks"] + 1
    assert after["reranked_recalls"] == before["reranked_recalls"]


def test_missing_model_hybrid_recall_with_dense_results(api, monkeypatch, tmp_path):
    """dense_results given + no model: BM25 still computed, dense order kept."""
    monkeypatch.setattr(api, "_rerank_enabled", True)
    monkeypatch.setattr(api, "_rerank_model_path", str(tmp_path / "no-such-reranker-model"))
    monkeypatch.setattr(api, "_rerank_plugin", None)
    dense_results = [
        {"id": "x-c", "text": TEXT_C, "score": 0.9},  # dense rank 1 (given)
        {"id": "x-a", "text": TEXT_A, "score": 0.5},
        {"id": "x-b", "text": TEXT_B, "score": 0.1},
        # Another session's MemoryItem must be dropped, never leaked.
        MemoryItem(
            id="x-other",
            tier="episodic",
            content=TEXT_A,
            summary=TEXT_A[:120],
            timestamp="2026-01-01T00:00:00+00:00",
            session_id="someone-else",
        ),
    ]

    results = api.hybrid_recall(_session("rerank-hybrid-missing"), QUERY, dense_results=dense_results, top_k=3)

    assert [r.id for r in results] == ["x-c", "x-a", "x-b"]  # given dense order
    assert all(r.rerank_score is None for r in results)
    by_id = {r.id: r for r in results}
    assert by_id["x-a"].bm25_score is not None and by_id["x-a"].bm25_score > 0
    assert by_id["x-a"].bm25_score > by_id["x-b"].bm25_score  # BM25 ranks A first
    assert api.last_recall_result["rerank_applied"] is False
    assert api.last_recall_result["bm25_applied"] is True


# ── success wiring with fake CrossEncoder (fast, deterministic) ────────────


def test_fake_plugin_rerank_reorders_recall_and_caps_top_n(api, monkeypatch):
    _enable_fake_rerank(api, monkeypatch, rerank_top_n=2)
    session = _session("rerank-fake")
    ids = _store_crafted(api, session)
    before = _stats(api)

    results = api.recall(session, QUERY, top_k=5, tier="episodic")

    # rerank_top_n=2 caps the returned count; fake scores order A > C > B.
    assert [r.id for r in results] == [ids["A"], ids["C"]]
    assert [r.rerank_score for r in results] == [9.0, 5.0]
    assert results[0].metadata["rerank_applied"] is True
    assert results[0].metadata["rerank_score"] == 9.0
    assert results[0].metadata["dense_rank"] == 3  # A was dense-last
    assert results[0].bm25_score is not None and results[0].bm25_score > 0
    assert results[0].metadata["bm25_rank"] is not None
    # Dense relevance preserved alongside the rerank score.
    assert results[0].relevance == 0.0

    last = api.last_recall_result
    assert last["rerank_applied"] is True
    assert last["reason"] is None
    assert last["returned_count"] == 2
    assert _stats(api)["reranked_recalls"] == before["reranked_recalls"] + 1


def test_fake_plugin_hybrid_recall_with_dense_results(api, monkeypatch):
    _enable_fake_rerank(api, monkeypatch)

    results = api.hybrid_recall(
        _session("rerank-fake-hybrid"),
        QUERY,
        dense_results=[
            {"id": "x-c", "text": TEXT_C, "score": 0.9},
            {"id": "x-b", "text": TEXT_B, "score": 0.5},
            {"id": "x-a", "text": TEXT_A, "score": 0.1},
        ],
        top_k=3,
    )

    assert [r.id for r in results] == ["x-a", "x-c", "x-b"]
    assert [r.rerank_score for r in results] == [9.0, 5.0, 1.0]
    assert api.last_recall_result["rerank_applied"] is True
    assert api.last_recall_result["bm25_applied"] is True


# ── REAL model ─────────────────────────────────────────────────────────────


@pytest.mark.integration
@pytest.mark.slow
@pytest.mark.skipif(
    _REAL_MODEL_DIR is None,
    reason=(
        f"no local reranker weights (looked in {DEFAULT_MODEL_DIR} and "
        f"{FALLBACK_MODEL_DIR})"
    ),
)
def test_real_cross_encoder_rerank_reorders_recall(api, monkeypatch):
    monkeypatch.setattr(api, "_rerank_model_path", None)
    monkeypatch.setattr(api, "_rerank_plugin", None)  # real plugin, lazy load
    monkeypatch.setattr(api, "_rerank_top_n", None)
    monkeypatch.setattr(api, "_rerank_overfetch", 3.0)
    session = _session("rerank-real")
    ids = _store_crafted(api, session)
    label_by_id = {v: k for k, v in ids.items()}

    # Dense baseline from the same store (rerank toggled off for the probe).
    monkeypatch.setattr(api, "_rerank_enabled", False)
    dense = api.recall(session, QUERY, top_k=3, tier="episodic")
    dense_ids = [r.id for r in dense]
    assert dense_ids == [ids["C"], ids["B"], ids["A"]]  # newest first

    monkeypatch.setattr(api, "_rerank_enabled", True)
    results = api.recall(session, QUERY, top_k=3, tier="episodic")

    print(
        "REAL rerank ranking (label, rerank_score, bm25_score, dense_rank): "
        + ", ".join(
            f"{label_by_id[r.id]}={r.rerank_score:.4f}/"
            f"{(r.bm25_score or 0.0):.4f}/rank{r.metadata.get('dense_rank')}"
            for r in results
        )
    )

    # Order actually changed under the real CrossEncoder: the oldest,
    # most relevant memory (A) is promoted from dense-last to top.
    assert [r.id for r in results] != dense_ids
    assert results[0].id == ids["A"]
    assert {r.id for r in results} == set(ids.values())

    scores = [r.rerank_score for r in results]
    assert all(isinstance(s, float) and math.isfinite(s) for s in scores)
    assert scores == sorted(scores, reverse=True)
    for item in results:
        assert item.metadata["rerank_applied"] is True
        assert item.metadata["rerank_score"] == item.rerank_score
        assert isinstance(item.bm25_score, float)
        assert item.relevance == 0.0  # dense relevance untouched by rerank
    by_id = {r.id: r for r in results}
    assert by_id[ids["A"]].metadata["dense_rank"] == 3
    assert by_id[ids["C"]].metadata["dense_rank"] == 1
    # Real BM25 over the pool ranks A (phrase twice + densest) first.
    assert max(results, key=lambda r: r.bm25_score or 0.0).id == ids["A"]

    last = api.last_recall_result
    assert last["rerank_enabled"] is True
    assert last["rerank_applied"] is True
    assert last["reason"] is None
    assert last["candidate_count"] == 3
    assert last["returned_count"] == 3
    assert last["bm25_applied"] is True
    assert last["model_path"] and "reranker" in last["model_path"]

    health = api.health()
    assert health["last_recall"]["rerank_applied"] is True
    assert health["rerank"]["available"] is True
    assert health["rerank"]["model_loaded"] is True

"""Unit tests for the memory rerank plugin.

Structure tests use a FAKE cross-encoder seam (injected object with a
``predict(pairs, ...)`` method returning fixed scores) — no model is loaded.
One real-model smoke test at the end is skipped when the downloaded
Qwen3-Reranker weights are absent, and otherwise ranks real texts with the
actual local model.
"""

from __future__ import annotations

import asyncio
import math

import pytest

from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.registry import PluginRegistry
from jarvis_one.plugins.memory_rerank.plugin import (
    DEFAULT_MODEL_DIR,
    FALLBACK_MODEL_DIR,
    MemoryRerankPlugin,
    Plugin as RerankPluginExport,
    _looks_complete,
    bm25_scores,
    reciprocal_rank_fusion,
    tokenize,
)


def make_context(**settings) -> PluginContext:
    return PluginContext(settings=settings, events=EventBus(), memory=None)


class FakeCrossEncoder:
    """Deterministic stand-in with the real CrossEncoder.predict seam.

    Scores come from an explicit text->score map (default 0.0), so tests
    assert exact values and ordering effects of the plugin itself.
    """

    def __init__(self, scores_by_text: dict[str, float] | None = None) -> None:
        self.scores_by_text = dict(scores_by_text or {})
        self.calls: list[list[tuple[str, str]]] = []

    def predict(self, pairs, batch_size=32, show_progress_bar=False, **kwargs):
        self.calls.append(list(pairs))
        return [self.scores_by_text.get(text, 0.0) for _query, text in pairs]


def make_plugin(fake: FakeCrossEncoder | None = None, **kwargs) -> MemoryRerankPlugin:
    return MemoryRerankPlugin(cross_encoder=fake, **kwargs)


# ── tokenize / BM25 ──────────────────────────────────────────────────────────


def test_tokenize_lowercases_and_splits_on_non_alphanumeric():
    assert tokenize("Hello, World! foo_bar 42") == ["hello", "world", "foo", "bar", "42"]


def test_bm25_ranks_relevant_document_first_and_zero_for_no_overlap():
    texts = [
        "the cat sat on the mat",
        "quantum computing breakthrough in superconducting qubits",
        "cooking pasta with fresh tomatoes",
    ]
    scores = bm25_scores("quantum qubits", texts)
    assert scores[1] > scores[0] == 0.0
    assert scores[2] == 0.0
    assert all(math.isfinite(s) for s in scores)


def test_bm25_prefers_denser_term_matches_and_exact_match_wins():
    texts = [
        "apple",
        "apple banana cherry date elderberry fig grape hazel iris jasmine kiwi",
        "banana cherry",
        "date elderberry",
        "fig grape",
    ]
    scores = bm25_scores("apple", texts)
    assert scores[0] > scores[1] > 0.0
    assert scores[2:] == [0.0, 0.0, 0.0]


def test_bm25_empty_corpus_and_empty_documents():
    assert bm25_scores("anything", []) == []
    assert bm25_scores("anything", ["", ""]) == [0.0, 0.0]
    assert bm25_scores("", ["some text"]) == [0.0]


def test_bm25_common_term_gets_floored_positive_idf():
    # 'apple' is in every document -> raw idf negative -> floored, still > 0.
    texts = ["apple one", "apple two", "apple three"]
    scores = bm25_scores("apple", texts)
    assert all(s > 0 for s in scores)


# ── reciprocal-rank fusion ───────────────────────────────────────────────────


def test_rrf_scores_and_ranks_match_hand_computed_values():
    fused = reciprocal_rank_fusion([["a", "b", "c"], ["b", "a"]], k=60)
    by_id = {e["id"]: e for e in fused}
    # a: rank1 in list0 + rank2 in list1; b: rank2 + rank1; c: rank3 only.
    assert by_id["a"]["rrf_score"] == pytest.approx(1 / 61 + 1 / 62)
    assert by_id["b"]["rrf_score"] == pytest.approx(1 / 62 + 1 / 61)
    assert by_id["c"]["rrf_score"] == pytest.approx(1 / 63)
    assert by_id["a"]["ranks"] == [1, 2]
    assert by_id["b"]["ranks"] == [2, 1]
    assert by_id["c"]["ranks"] == [3, None]
    # a and b tie; first-seen order (a, from list 0 head) wins.
    assert [e["id"] for e in fused] == ["a", "b", "c"]


def test_rrf_deduplicates_within_a_list_keeping_best_rank():
    fused = reciprocal_rank_fusion([["x", "y", "x"]], k=60)
    by_id = {e["id"]: e for e in fused}
    assert by_id["x"]["ranks"] == [1]
    assert by_id["x"]["rrf_score"] == pytest.approx(1 / 61)


# ── plugin lifecycle ─────────────────────────────────────────────────────────


def test_plugin_is_exported_for_discovery():
    assert RerankPluginExport is MemoryRerankPlugin


def test_plugin_registers_tools_via_registry():
    reg = PluginRegistry(make_context())
    discovered = reg.discover()
    assert "memory_rerank" in discovered
    plugin = reg.plugins["memory_rerank"]
    assert isinstance(plugin, MemoryRerankPlugin)
    tool_names = {spec.name for spec in plugin.tools()}
    assert {"rerank.rank", "rerank.hybrid", "rerank.status"} <= tool_names


def test_setup_reads_config_without_loading_model(tmp_path):
    calls: list = []
    plugin = MemoryRerankPlugin()
    plugin._cross_encoder_factory = lambda *a, **k: calls.append((a, k))  # type: ignore[assignment]
    model_dir = tmp_path / "reranker"
    model_dir.mkdir()
    (model_dir / "config.json").write_text("{}")
    (model_dir / "model.safetensors").write_bytes(b"")  # completeness marker only

    asyncio.run(
        plugin.setup(
            make_context(
                memory_rerank={
                    "model_path": str(model_dir),
                    "device": "cpu",
                    "batch_size": 7,
                    "default_top_n": 3,
                }
            )
        )
    )

    assert plugin._cross_encoder is None  # lazy: nothing loaded in setup
    assert calls == []
    assert plugin.resolved_model_path() == str(model_dir)
    assert plugin.device == "cpu"
    assert plugin.batch_size == 7
    assert plugin.default_top_n == 3


# ── rerank.rank with fake model ──────────────────────────────────────────────


def test_rank_sync_orders_by_fake_scores_and_preserves_ids():
    fake = FakeCrossEncoder({"relevant cats": 9.5, "dogs": 1.0, "stocks": -2.0})
    plugin = make_plugin(fake)
    out = plugin.rank_sync(
        "pets", ["dogs", "relevant cats", "stocks"], ids=["d1", "c1", "s1"]
    )
    assert out["available"] is True
    assert out["reason"] is None
    assert [r["id"] for r in out["results"]] == ["c1", "d1", "s1"]
    assert [r["score"] for r in out["results"]] == [9.5, 1.0, -2.0]
    assert out["results"][0]["text"] == "relevant cats"
    # The fake seam received (query, text) pairs.
    assert fake.calls == [[("pets", "dogs"), ("pets", "relevant cats"), ("pets", "stocks")]]


def test_rank_sync_top_n_and_default_ids():
    fake = FakeCrossEncoder({"a": 3.0, "b": 2.0, "c": 1.0})
    plugin = make_plugin(fake)
    out = plugin.rank_sync("q", ["c", "a", "b"], top_n=2)
    assert [r["id"] for r in out["results"]] == [1, 2]
    assert [r["text"] for r in out["results"]] == ["a", "b"]


def test_rank_sync_rejects_mismatched_ids():
    plugin = make_plugin(FakeCrossEncoder())
    with pytest.raises(ValueError, match="does not match"):
        plugin.rank_sync("q", ["a", "b"], ids=["only-one"])


def test_rank_tool_returns_honest_error_for_mismatched_ids():
    plugin = make_plugin(FakeCrossEncoder())
    out = asyncio.run(plugin._tool_rank("q", ["a"], ids=["x", "y"]))
    assert out["available"] is False
    assert "does not match" in out["reason"]
    assert out["results"] == []


def test_rank_sync_empty_texts_never_loads_model(tmp_path):
    plugin = MemoryRerankPlugin(model_path=str(tmp_path / "missing"))
    out = plugin.rank_sync("q", [])
    assert out["available"] is True
    assert out["results"] == []
    assert plugin._cross_encoder is None


def test_rank_sync_empty_query_is_honest_without_loading(tmp_path):
    plugin = MemoryRerankPlugin(model_path=str(tmp_path / "missing"))
    out = plugin.rank_sync("   ", ["some text"])
    assert out["available"] is False
    assert out["reason"] == "query is empty"
    assert plugin._cross_encoder is None


# ── honest degradation when model/deps missing ───────────────────────────────


def test_missing_model_reports_unavailable_with_reason(tmp_path):
    plugin = MemoryRerankPlugin(model_path=str(tmp_path / "does-not-exist"))
    out = plugin.rank_sync("query", ["some text"])
    assert out["available"] is False
    assert "not found locally" in out["reason"]
    assert out["model_path"] is None
    assert out["model_loaded"] is False
    assert out["results"] == []


def test_missing_model_status_does_not_load_anything(tmp_path):
    plugin = MemoryRerankPlugin(model_path=str(tmp_path / "does-not-exist"))
    status = asyncio.run(plugin._tool_status())
    assert status["available"] is False
    assert status["reason"]
    assert status["model_loaded"] is False
    assert plugin._cross_encoder is None


def test_incomplete_model_dir_is_treated_as_unavailable(tmp_path):
    incomplete = tmp_path / "partial"
    incomplete.mkdir()
    (incomplete / "config.json").write_text("{}")  # no weights file
    plugin = MemoryRerankPlugin(model_path=str(incomplete))
    assert plugin.resolved_model_path() is None
    assert _looks_complete(incomplete) is False
    out = plugin.rank_sync("q", ["text"])
    assert out["available"] is False
    assert out["results"] == []


def test_factory_import_error_becomes_honest_reason(tmp_path):
    plugin = MemoryRerankPlugin(model_path=str(tmp_path / "m"))
    plugin.model_path = str(tmp_path / "m")

    def boom(*args, **kwargs):
        raise ImportError("No module named 'sentence_transformers'")

    plugin._cross_encoder_factory = boom  # type: ignore[assignment]
    # Point resolution at a complete-looking dir so the factory is reached.
    model_dir = tmp_path / "m"
    model_dir.mkdir()
    (model_dir / "config.json").write_text("{}")
    (model_dir / "model.safetensors").write_bytes(b"x")
    out = plugin.rank_sync("q", ["text"])
    assert out["available"] is False
    assert "sentence-transformers is not installed" in out["reason"]


# ── rerank.hybrid with fake model ────────────────────────────────────────────

DENSE = [
    {"id": "d3", "text": "totally unrelated cooking recipe", "score": 0.9},
    {"id": "d1", "text": "alpha beta gamma", "score": 0.7},
    {"id": "d2", "text": "alpha delta epsilon", "score": 0.5},
]
CANDIDATES = [{"id": "d4", "text": "alpha beta beta beta"}]
FAKE_SCORES = {
    "alpha beta beta beta": 10.0,   # d4 — fake model loves it
    "alpha beta gamma": 5.0,        # d1
    "alpha delta epsilon": 1.0,     # d2
    "totally unrelated cooking recipe": -3.0,  # d3
}


def test_hybrid_fuses_then_reranks_with_fake_scores():
    fake = FakeCrossEncoder(FAKE_SCORES)
    plugin = make_plugin(fake)
    out = plugin.hybrid_sync("alpha beta", DENSE, CANDIDATES, top_n=4)

    assert out["available"] is True
    assert out["reranked"] is True
    # Final order is the cross-encoder's, not the dense order.
    assert [r["id"] for r in out["results"]] == ["d4", "d1", "d2", "d3"]
    assert [r["score"] for r in out["results"]] == [10.0, 5.0, 1.0, -3.0]

    by_id = {r["id"]: r for r in out["results"]}
    assert by_id["d3"]["dense_rank"] == 1          # dense put it first...
    assert by_id["d3"]["bm25_rank"] is None        # ...but BM25 scored it 0
    assert by_id["d3"]["bm25_score"] == 0.0
    assert by_id["d1"]["dense_rank"] == 2
    assert by_id["d1"]["bm25_rank"] is not None and by_id["d1"]["bm25_score"] > 0
    assert by_id["d4"]["dense_rank"] is None       # candidate-only doc
    assert by_id["d4"]["bm25_rank"] is not None
    assert all(r["rrf_score"] > 0 for r in out["results"])
    # Fusion stage is exposed for inspection and covers the whole pool.
    assert {f["id"] for f in out["fused"]} == {"d1", "d2", "d3", "d4"}


def test_hybrid_only_sends_fusion_top_n_to_the_reranker():
    fake = FakeCrossEncoder(FAKE_SCORES)
    plugin = make_plugin(fake)
    out = plugin.hybrid_sync("alpha beta", DENSE, CANDIDATES, top_n=1, fusion_top_n=2)
    assert len(fake.calls) == 1
    sent_texts = [text for _q, text in fake.calls[0]]
    fused_top2 = [f["text"] for f in out["fused"][:2]]
    assert sent_texts == fused_top2
    assert len(out["results"]) == 1


def test_hybrid_without_model_returns_real_fusion_marked_not_reranked(tmp_path):
    plugin = MemoryRerankPlugin(model_path=str(tmp_path / "missing"))
    out = plugin.hybrid_sync("alpha beta", DENSE, CANDIDATES, top_n=4)
    assert out["available"] is False
    assert "not found locally" in out["reason"]
    assert out["reranked"] is False
    # Fusion results are real computed output, honestly score-less.
    assert out["results"]
    assert all(r["score"] is None for r in out["results"])
    assert [r["id"] for r in out["results"]] == [f["id"] for f in out["fused"]]


def test_hybrid_tool_accepts_parallel_texts_and_ids():
    fake = FakeCrossEncoder(FAKE_SCORES)
    plugin = make_plugin(fake)
    out = asyncio.run(
        plugin._tool_hybrid(
            query="alpha beta",
            texts=["alpha delta epsilon", "alpha beta gamma"],
            ids=[2, 1],
            top_n=2,
        )
    )
    assert out["available"] is True
    assert out["reranked"] is True
    assert [r["id"] for r in out["results"]] == [1, 2]


def test_hybrid_dense_only_pool_when_no_candidates():
    fake = FakeCrossEncoder(FAKE_SCORES)
    plugin = make_plugin(fake)
    out = plugin.hybrid_sync("alpha beta", DENSE, top_n=3)
    assert out["available"] is True
    assert {r["id"] for r in out["results"]} <= {"d1", "d2", "d3"}
    assert [r["id"] for r in out["results"]] == ["d1", "d2", "d3"]


def test_hybrid_empty_query_returns_no_results():
    plugin = make_plugin(FakeCrossEncoder(FAKE_SCORES))
    out = plugin.hybrid_sync("  ", DENSE, CANDIDATES)
    assert out["available"] is True
    assert out["results"] == []
    assert out["fused"] == []


# ── real-model smoke test (skipped when weights are absent) ─────────────────

_REAL_MODEL_DIR = DEFAULT_MODEL_DIR if _looks_complete(DEFAULT_MODEL_DIR) else (
    FALLBACK_MODEL_DIR if _looks_complete(FALLBACK_MODEL_DIR) else None
)


@pytest.mark.integration
@pytest.mark.slow
@pytest.mark.skipif(
    _REAL_MODEL_DIR is None,
    reason=(
        f"no local reranker weights (looked in {DEFAULT_MODEL_DIR} and "
        f"{FALLBACK_MODEL_DIR})"
    ),
)
def test_real_model_smoke_ranks_texts():
    plugin = MemoryRerankPlugin(model_path=str(_REAL_MODEL_DIR))
    query = "What is the capital of France?"
    texts = [
        "The capital of France is Paris, a major European city known for art.",
        "Cooking pasta requires boiling salted water in a large pot.",
        "Photosynthesis is how plants convert sunlight into chemical energy.",
        "The stock market rose today after strong earnings reports.",
        "Paris is the capital city of France and its largest metropolis.",
    ]
    out = plugin.rank_sync(query, texts, top_n=5, ids=list(range(len(texts))))
    assert out["available"] is True, out["reason"]
    assert out["model_loaded"] is True
    assert len(out["results"]) == 5
    scores = [r["score"] for r in out["results"]]
    assert all(isinstance(s, float) and math.isfinite(s) for s in scores)
    assert scores == sorted(scores, reverse=True)
    top_text = out["results"][0]["text"].lower()
    assert "capital" in top_text and "france" in top_text

"""Unit tests for the research plugins (AVIS + local paper index)."""

from __future__ import annotations

import asyncio
import json

import numpy as np
import pytest

from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.registry import PluginRegistry
from jarvis_one.platform.text import text_similarity, tokenize
from jarvis_one.plugins.research_avis.plugin import AVISResearchPlugin
from jarvis_one.plugins.research_papers.plugin import ResearchPapersPlugin


def make_context(**settings) -> PluginContext:
    return PluginContext(settings=settings, events=EventBus())


# ── text helpers ────────────────────────────────────────────────────────────

def test_text_similarity_is_symmetric_and_bounded():
    a = "Transformers use self-attention to model sequences"
    b = "Self-attention lets transformers model sequence data"
    score = text_similarity(a, b)
    assert 0.0 < score < 1.0
    assert score == pytest.approx(text_similarity(b, a))
    assert text_similarity("", "anything") == 0.0
    assert text_similarity("same text", "same text") == 1.0


def test_tokenize_removes_stopwords():
    assert tokenize("The quick brown fox and the dog") == ["quick", "brown", "fox", "dog"]


# ── AVIS plugin ─────────────────────────────────────────────────────────────

def test_research_plugins_are_discovered():
    reg = PluginRegistry(make_context())
    discovered = reg.discover()
    assert "research_avis" in discovered
    assert "research_papers" in discovered
    assert isinstance(reg.plugins["research_avis"], AVISResearchPlugin)
    assert isinstance(reg.plugins["research_papers"], ResearchPapersPlugin)


def test_avis_tools_are_declared():
    plugin = AVISResearchPlugin()
    tools = {spec.name for spec in plugin.tools()}
    assert tools == {
        "research.verify_claim",
        "research.drift_check",
        "research.halt_decision",
        "research.avis_run",
    }


def test_verify_claim_supported_and_unsupported():
    plugin = AVISResearchPlugin()

    supported = asyncio.run(plugin._tool_verify_claim(
        claim="Self-attention models long-range dependencies",
        evidence=[
            "Self-attention allows models to capture long-range dependencies.",
            "Cooking pasta requires boiling water.",
        ],
    ))
    assert supported["supported"] is True
    assert supported["best_evidence_index"] == 0
    assert supported["score"] > 0.5

    unsupported = asyncio.run(plugin._tool_verify_claim(
        claim="The moon is made of cheese",
        evidence=["Transformers stack attention layers."],
    ))
    assert unsupported["supported"] is False


def test_verify_claim_requires_evidence():
    plugin = AVISResearchPlugin()
    result = asyncio.run(plugin._tool_verify_claim(claim="anything", evidence=[]))
    assert result["supported"] is False
    assert "error" in result


def test_drift_check_detects_shift():
    plugin = AVISResearchPlugin()
    rng = np.random.RandomState(0)
    reference = rng.normal(0, 1, size=(80, 8))
    same = rng.normal(0, 1, size=(40, 8))
    shifted = rng.normal(4, 1, size=(40, 8))

    stable = asyncio.run(plugin._tool_drift_check(reference, same, significance=0.01))
    assert stable["shift_detected"] is False

    moved = asyncio.run(plugin._tool_drift_check(reference, shifted, significance=0.01))
    assert moved["shift_detected"] is True
    assert moved["mmd2"] > stable["mmd2"]


def test_drift_check_validates_inputs():
    plugin = AVISResearchPlugin()
    result = asyncio.run(plugin._tool_drift_check([[1, 2]], [[1, 2]]))
    assert "error" in result


def test_halt_decision_tiers():
    plugin = AVISResearchPlugin()

    answered = asyncio.run(plugin._tool_halt_decision(
        e_value=100.0,
        prediction_set=["42"],
        shift_detected=False,
        stop_step=3,
        max_steps=50,
    ))
    assert answered["decision"] == "ANSWER"
    assert answered["confidence"] == "HIGH"

    escalated = asyncio.run(plugin._tool_halt_decision(
        e_value=1.0,
        prediction_set=["42", "43", "44", "45"],
        shift_detected=True,
        stop_step=50,
        max_steps=50,
    ))
    assert escalated["decision"] in {"ESCALATE", "ABSTAIN"}


def test_avis_run_produces_decision_and_set():
    plugin = AVISResearchPlugin()
    result = asyncio.run(plugin._tool_avis_run(
        query="What is the capital of France?",
        candidates=["Paris", "Berlin", "Lyon"],
    ))
    assert result["answer"] == "Paris"
    assert result["decision"] in {"ANSWER", "ANSWER_FLAGGED", "ABSTAIN", "ESCALATE"}
    assert result["prediction_set"]
    assert result["calibrated"] is False
    assert "screening only" in result["calibration_note"]


def test_avis_run_with_calibration_is_marked_calibrated():
    plugin = AVISResearchPlugin()
    result = asyncio.run(plugin._tool_avis_run(
        query="What is the capital of France?",
        candidates=["Paris", "Berlin"],
        calibration_scores=[0.1, 0.2, 0.15, 0.3, 0.05, 0.25],
    ))
    assert result["calibrated"] is True
    assert result["p_null"] == pytest.approx(0.175, abs=1e-6)


def test_avis_run_rejects_empty_candidates():
    plugin = AVISResearchPlugin()
    result = asyncio.run(plugin._tool_avis_run(query="q", candidates=[]))
    assert "error" in result


# ── paper index ─────────────────────────────────────────────────────────────

@pytest.fixture()
def papers_plugin(tmp_path):
    corpus = tmp_path / "papers"
    corpus.mkdir()
    (corpus / "attention.txt").write_text(
        "Self-attention transforms sequences. Transformers stack attention layers "
        "to model long range dependencies in language.",
        encoding="utf-8",
    )
    (corpus / "pasta.md").write_text(
        "Boil water and cook pasta until al dente. Add salt to the water.",
        encoding="utf-8",
    )
    (corpus / "ignored.bin").write_bytes(b"\x00\x01\x02")

    plugin = ResearchPapersPlugin()
    settings = {
        "research_papers": {
            "corpus": str(corpus),
            "index": str(tmp_path / "index.json"),
        }
    }
    asyncio.run(plugin.setup(make_context(**settings)))
    return plugin, corpus, tmp_path


def test_papers_index_and_search(papers_plugin):
    plugin, corpus, tmp_path = papers_plugin

    indexed = asyncio.run(plugin._tool_index(force=True))
    assert indexed["indexed"] == 2
    assert indexed["new_or_updated"] == 2

    results = asyncio.run(plugin._tool_search("transformer attention", top_k=5))
    assert results["count"] >= 1
    assert results["results"][0]["relative_path"] == "attention.txt"

    stats = asyncio.run(plugin._tool_stats())
    assert stats["documents"] == 2
    assert stats["corpus_exists"] is True

    stored = json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))
    assert stored["version"] == 1
    assert len(stored["documents"]) == 2


def test_papers_index_reuses_unchanged_documents(papers_plugin):
    plugin, _, _ = papers_plugin
    asyncio.run(plugin._tool_index(force=True))
    second = asyncio.run(plugin._tool_index())
    assert second["unchanged"] == 2
    assert second["new_or_updated"] == 0


def test_papers_get_and_missing_id(papers_plugin):
    plugin, _, _ = papers_plugin
    asyncio.run(plugin._tool_index(force=True))
    doc_id = plugin.documents[0]["id"]

    found = asyncio.run(plugin._tool_get(doc_id))
    assert found["id"] == doc_id
    assert found["snippet"]

    missing = asyncio.run(plugin._tool_get("nope"))
    assert "error" in missing


def test_papers_empty_corpus_is_graceful(tmp_path):
    plugin = ResearchPapersPlugin()
    settings = {
        "research_papers": {
            "corpus": str(tmp_path / "empty"),
            "index": str(tmp_path / "empty_index.json"),
        }
    }
    asyncio.run(plugin.setup(make_context(**settings)))

    indexed = asyncio.run(plugin._tool_index())
    assert indexed["indexed"] == 0
    assert asyncio.run(plugin._tool_search("anything"))["count"] == 0


# ── gateway ─────────────────────────────────────────────────────────────────

def test_gateway_exposes_research_routes():
    from jarvis_one.gateway.app import app

    paths = app.openapi()["paths"]
    for path in (
        "/api/research/verify_claim",
        "/api/research/drift_check",
        "/api/research/halt_decision",
        "/api/research/avis_run",
        "/api/research/papers/index",
        "/api/research/papers/search",
        "/api/research/papers/stats",
    ):
        assert path in paths

"""Unit tests for Wave 5: Biomimetic 4-network memory, SurprisalGate, MutableRAG, Grounded Critic & Harness Evolution."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jarvis_one.platform.biomimetic_memory import BiomimeticMemory, SurprisalGate
from jarvis_one.platform.critic_harness import GroundedCritic, HarnessEvolver
from jarvis_one.platform.memory_api import MemoryAPI


def test_surprisal_gate_filters_filler_and_duplicates():
    gate = SurprisalGate(threshold=0.25)
    assert gate.evaluate("ok")["novel"] is False
    assert gate.evaluate("Thanks!")["novel"] is False
    assert gate.evaluate("hello")["novel"] is False
    assert gate.evaluate("ok", has_facts=True)["novel"] is True

    first = gate.evaluate("Configured llama-swap on port 8080 with Vulkan backend")
    assert first["novel"] is True
    dup = gate.evaluate("Configured llama-swap on port 8080 with Vulkan backend")
    assert dup["novel"] is False
    assert dup["reason"] == "low_surprisal_duplicate"


def test_biomimetic_mutablerag_reconsolidates_contradictions_and_edges(tmp_path: Path):
    bio = BiomimeticMemory(db_path=tmp_path / "bio.sqlite")
    r1 = bio.retain(
        "JARVIS uses llama-cpp-python in-process",
        network="world",
        entity="jarvis_backend",
        slot="inference_engine",
    )
    assert r1["stored"] is True and r1["reconsolidated"] is False

    # Identical repeat reinforces existing node rather than duplicating
    r_same = bio.retain(
        "JARVIS uses llama-cpp-python in-process",
        network="world",
        entity="jarvis_backend",
        slot="inference_engine",
    )
    assert r_same["reinforced_existing"] is True
    assert r_same["node_id"] == r1["node_id"]

    # Contradicting update supersedes r1 and records a `contradicts` edge
    r2 = bio.retain(
        "JARVIS migrated to llama-swap with native llama-server Vulkan",
        network="world",
        entity="jarvis_backend",
        slot="inference_engine",
    )
    assert r2["reconsolidated"] is True
    assert r1["node_id"] in r2["superseded_ids"]

    active = bio.recall("inference_engine llama", networks=["world"], cross_session=True)
    assert len(active) == 1
    assert "llama-swap" in active[0]["content"]
    assert any(e["edge_type"] == "contradicts" for e in active[0]["edges"])


def test_biomimetic_session_isolation_and_decay(tmp_path: Path):
    bio = BiomimeticMemory(db_path=tmp_path / "bio.sqlite")
    r_a = bio.retain("Alpha secret project timeline launched today", network="experience", session_id="sA", importance=0.4)
    bio.retain("Beta completely different deployment milestone", network="experience", session_id="sB", importance=0.4)

    hits_a = bio.recall("milestone", session_id="sA", cross_session=False)
    assert all(h["session_id"] in {"sA", "__global__"} for h in hits_a)

    # Backdate last_accessed by 120 days to verify exponential decay & pruning
    old = (datetime.now(timezone.utc) - timedelta(days=120)).isoformat()
    with bio._connect() as conn:
        conn.execute("UPDATE nodes SET last_accessed = ? WHERE id = ?", (old, r_a["node_id"]))
    decay_res = bio.apply_decay(half_life_days=30.0, prune_below=0.08)
    assert decay_res["decayed"] >= 1
    assert decay_res["pruned"] >= 1


def test_grounded_critic_classifies_failures_and_tracks_recovery(tmp_path: Path):
    critic = GroundedCritic(db_path=tmp_path / "critic.sqlite")
    d1 = critic.diagnose_symbolic(run_id="r1", tool="system.file_read", error="File not found: Desktop/a.txt")
    assert d1["failure_class"] == "path_error"
    d2 = critic.diagnose_symbolic(run_id="r2", tool="system.shell", error="SyntaxWarning: invalid escape sequence '\\c'")
    assert d2["failure_class"] == "bad_flag"
    d3 = critic.diagnose_symbolic(run_id="r3", tool="automation.ui_action", error="no UIA element matched name='Save'")
    assert d3["failure_class"] == "ui_stale_element"
    critic.mark_recovered(d1["id"])
    hist = critic.history(limit=10)
    assert hist["counts_by_class"]["path_error"] == 1
    assert any(e["id"] == d1["id"] and e["recovered"] == 1 for e in hist["events"])


def test_harness_evolver_promotes_and_records_config(tmp_path: Path):
    ev = HarnessEvolver(db_path=tmp_path / "critic.sqlite")
    res = ev.evolve_step(label="wave5-unit")
    assert res["ok"] is True
    assert res["promoted"] is True
    assert res["score"] > 0
    active = ev.active_config()
    assert active["label"] == "wave5-unit"
    assert abs(active["vector_w"] + active["bm25_w"] + active["graph_w"] - 1.0) < 0.01


def test_memory_api_surprisal_gate_preserves_episodic_history(tmp_path: Path):
    class _StubArchival:
        def __init__(self) -> None:
            self.writes: list[str] = []

        def store_conversation(self, *, user_msg: str, assistant_msg: str, metadata: dict) -> None:
            self.writes.append(user_msg)

    mem = MemoryAPI(settings={"memory": {"persist_directory": str(tmp_path / "mem")}})
    stub = _StubArchival()
    mem.archival = stub  # type: ignore[assignment]

    mem.remember("s1", "ok", "Got it.")
    mem.remember("s1", "Configured Ryzen Vega 8 Vulkan llama-swap pool on 127.0.0.1:8080", "Noted.")

    assert len(stub.writes) == 1
    assert "llama-swap" in stub.writes[0]
    turns = mem.recent_turns("s1", limit=10)
    assert len(turns) == 2


def test_closed_loop_harness_weights_biomimetic_recall_and_critic_repair(tmp_path: Path):
    import json
    from typing import Any
    from jarvis_one.platform.orchestrator import WorklistOrchestrator, WorklistRun, WorklistStep

    captured: dict[str, Any] = {}

    class _FakeModels:
        async def generate(self, prompt, *, system="", json_schema=None, **kwargs):
            captured["prompt"] = prompt
            captured["schema"] = json_schema
            return {
                "content": json.dumps({"retry": True, "tool": "system.files", "arguments": {"folder": "desktop"}}),
                "backend": "fake",
                "model": "fake",
            }

    orch = WorklistOrchestrator(models=_FakeModels(), checkpoint_dir=tmp_path / "ck")
    orch.catalog = lambda: [  # type: ignore[method-assign]
        {"name": "system.files", "description": "list files", "category": "files", "safety": "safe", "parameters": {}},
        {"name": "system.file_read", "description": "read file", "category": "files", "safety": "safe", "parameters": {}},
    ]
    orch.biomimetic.retain(
        "Always resolve desktop path with Path.home() before calling system.file_read",
        network="opinion",
        entity="system.file_read",
        slot="path_error",
        confidence=0.95,
        importance=0.9,
    )
    orch.harness.evolve_step(label="loop-check")
    ctx = orch._recall_context("s1", "read desktop file")
    assert "bio:opinion" in ctx
    assert len(orch._last_recalled_bio_ids) >= 1

    # Verify weighted recall responds to custom weights
    w_hits = orch.biomimetic.recall("desktop path", weights={"vector_w": 0.4, "bm25_w": 0.4, "graph_w": 0.2, "top_k": 3})
    assert w_hits and w_hits[0]["score"] > 0

    run = WorklistRun(run_id="r1", session_id="s1", goal="read desktop file", intent="action")
    step = WorklistStep(id=1, title="read", tool="system.file_read", arguments={"path": "Desktop/a.txt"})
    repaired = asyncio.run(orch._try_repair_step(run, step, "File not found: Desktop/a.txt", backend="fake"))
    assert repaired is not None
    assert "Critic diagnosis [path_error]" in captured["prompt"]
    assert set(captured["schema"]["properties"]["tool"]["enum"]) == {"system.files", "system.file_read"}
    assert orch._last_critic_diag_id > 0

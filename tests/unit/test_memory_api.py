"""
Tests for the Phase 3 MemoryAPI.

Pure unit tests — they use ephemeral in-memory/SQLite stores. The embedding
model is loaded only from the local `models/` directory; when it is absent the
archival tier degrades honestly instead of downloading anything.
"""

from __future__ import annotations

import json
import sqlite3
import tempfile
from pathlib import Path

from jarvis_one.platform.memory_api import MemoryAPI, MemoryItem


def _make_api() -> MemoryAPI:
    """Create a MemoryAPI pointed at a temp directory."""
    tmp = tempfile.mkdtemp(prefix="jarvis_mem_test_")
    settings = {"memory": {"persist_directory": tmp}}
    return MemoryAPI(settings)


def test_health_all_tiers_ok():
    api = _make_api()
    h = api.health()
    assert h["working"] == "ok"
    assert h["episodic_sqlite"] is True
    assert h["semantic_sqlite"] is True


def test_remember_and_recall_roundtrip():
    api = _make_api()
    mid = api.remember(
        "s1",
        "my favorite color is blue",
        "Blue is a great choice!",
        facts=[{"key": "fav_color", "value": "blue", "category": "preference"}],
    )
    assert isinstance(mid, str) and len(mid) > 0

    results = api.recall("s1", "favorite color", top_k=5, tier="all")
    assert len(results) >= 1
    # The stored fact should be recallable
    joined = " ".join(r.content for r in results)
    assert "blue" in joined.lower() or any(r.tier == "semantic" for r in results)


def test_recall_filters_by_session():
    api = _make_api()
    api.remember("s1", "session one secret", "ack one")
    api.remember("s2", "session two secret", "ack two")

    r1 = api.recall("s1", "secret", top_k=5, tier="episodic")
    r2 = api.recall("s2", "secret", top_k=5, tier="episodic")
    assert len(r1) >= 1
    assert len(r2) >= 1
    # Different sessions should not leak episodic turns into each other's top result
    s1_texts = {r.content for r in r1}
    s2_texts = {r.content for r in r2}
    assert s1_texts.isdisjoint(s2_texts)


def test_forget_removes_memory():
    api = _make_api()
    mid = api.remember("s1", "to be deleted", "ack delete")

    # It should be recallable first
    before = api.recall("s1", "to be deleted", top_k=5, tier="episodic")
    assert any(r.id == str(mid) for r in before)

    removed = api.forget("s1", str(mid))
    assert removed is True

    after = api.recall("s1", "to be deleted", top_k=5, tier="episodic")
    assert not any(r.id == str(mid) for r in after)


def test_consolidate_runs_without_error():
    api = _make_api()
    api.remember("s1", "I live in Paris", "Nice city.")
    api.remember("s1", "I work in AI", "Cool field.")

    summary = api.consolidate("s1")
    assert summary["session_id"] == "s1"
    assert summary["turns_processed"] >= 1
    assert "errors" in summary


def test_profile_shape():
    api = _make_api()
    api.remember("s1", "my name is Ada", "Hello Ada!")
    prof = api.profile("Ada")
    assert prof["user_id"] == "Ada"
    assert "core" in prof
    assert "facts" in prof
    assert "entities" in prof
    assert "stats" in prof


def test_stats_tracking():
    api = _make_api()
    api.remember("s1", "a", "b")
    api.recall("s1", "a", top_k=3)
    stats = api.health()["stats"]
    assert stats["stored"] >= 1
    assert stats["recalled"] >= 1


def test_memory_item_dataclass():
    item = MemoryItem(
        id="x",
        tier="episodic",
        content="c",
        summary="s",
        timestamp="t",
        session_id="s1",
    )
    assert item.id == "x"
    assert item.relevance == 0.0


def test_migration_source_files_exist():
    """Existing data files that Phase 3 migration will read are present."""
    import pytest

    root = Path(__file__).resolve().parents[2]
    db = root / "data" / "db" / "assistant.db"
    if not db.exists():
        pytest.skip("local gitignored data/db/assistant.db not present in CI")
    assert db.exists()
    assert (root / "data" / "conversations" / "conversations.txt").exists()
    assert (root / "data" / "conversations" / "my_personal_chats.json").exists()
    assert (root / "data" / "training" / "training_data.jsonl").exists()


# ── local-only embedding resolution ─────────────────────────────────────────

def test_embedding_model_prefers_local_directory(tmp_path, monkeypatch):
    from jarvis_one.platform import memory_api

    embedder = tmp_path / "embedder"
    embedder.mkdir()
    (embedder / "config.json").write_text("{}")
    monkeypatch.setattr(memory_api, "MEMORY_EMBEDDER_DIR", embedder)

    assert memory_api._embedding_model_path({}) == embedder


def test_embedding_model_uses_configured_path(tmp_path, monkeypatch):
    from jarvis_one.platform import memory_api

    configured = tmp_path / "custom"
    configured.mkdir()
    (configured / "config.json").write_text("{}")
    monkeypatch.setattr(memory_api, "MEMORY_EMBEDDER_DIR", tmp_path / "missing")

    assert memory_api._embedding_model_path({"embedding_model": str(configured)}) == configured


def test_embedding_model_never_downloads_by_default(tmp_path, monkeypatch):
    from jarvis_one.platform import memory_api

    monkeypatch.setattr(memory_api, "MEMORY_EMBEDDER_DIR", tmp_path / "missing")

    assert memory_api._embedding_model_path({}) is None
    assert memory_api._embedding_model_path({"allow_model_download": False}) is None


def test_embedding_model_download_requires_explicit_opt_in(tmp_path, monkeypatch):
    from jarvis_one.platform import memory_api

    monkeypatch.setattr(memory_api, "MEMORY_EMBEDDER_DIR", tmp_path / "missing")

    assert memory_api._embedding_model_path({"allow_model_download": True}) == Path(
        "all-MiniLM-L6-v2"
    )


def test_assistant_db_schema():
    """assistant.db has the conversations table we expect to migrate."""
    import pytest

    root = Path(__file__).resolve().parents[2]
    db = root / "data" / "db" / "assistant.db"
    if not db.exists():
        pytest.skip("local gitignored data/db/assistant.db not present in CI")
    conn = sqlite3.connect(str(db))
    cur = conn.cursor()
    cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
    tables = {r[0] for r in cur.fetchall()}
    conn.close()
    assert "conversations" in tables
    assert "user_preferences" in tables


def test_cross_session_recall_and_graph_persistence(tmp_path):
    from jarvis_one.memory.knowledge_graph import Entity, Relationship

    mem_dir = tmp_path / "mem"
    api1 = MemoryAPI({"memory": {"persist_directory": str(mem_dir)}})
    assert api1.knowledge_graph is api1.graph

    api1.remember(
        "session_a",
        "my name is Ada and project phoenix uses port 9091",
        "Noted, Ada — project phoenix is on port 9091.",
        importance=0.9,
    )
    assert api1.knowledge_graph is not None
    api1.knowledge_graph.add_entity(Entity(entity_type="project", name="Phoenix"))
    api1.knowledge_graph.add_entity(Entity(entity_type="port", name="Port9091"))
    assert api1.knowledge_graph.add_relationship(
        Relationship(source="Phoenix", target="Port9091", relationship_type="runs_on")
    )

    # Default recall remains strictly session-isolated for episodic turns
    isolated = api1.recall("session_b", "9091", top_k=5, tier="episodic")
    assert isolated == []

    # Re-open a fresh MemoryAPI instance (simulates process/gateway restart)
    api2 = MemoryAPI({"memory": {"persist_directory": str(mem_dir)}})
    cross = api2.recall("session_b", "phoenix port 9091", top_k=5, tier="all", cross_session=True)
    joined = " ".join(item.content.lower() for item in cross)
    assert "9091" in joined
    assert "ada" in joined
    related = api2.knowledge_graph.get_related_entities("Phoenix")
    assert any(e.name == "Port9091" for e in related)


def test_clear_session_preserves_other_sessions_and_semantic_facts(tmp_path):
    mem_dir = tmp_path / "mem_clear"
    api = MemoryAPI({"memory": {"persist_directory": str(mem_dir)}})
    api.remember(
        "wa_s1",
        "hello",
        "hi there",
        facts=[{"category": "personal", "key": "owner_city", "value": "Kolkata"}],
    )
    api.remember("web_s2", "other secret", "kept safe")

    cleared = api.clear_session(session_id="wa_s1")
    assert cleared["ok"] is True
    assert cleared["deleted_sqlite"] >= 1
    assert api.recent_turns("wa_s1") == []
    assert len(api.recent_turns("web_s2")) == 1
    assert any(f.get("value") == "Kolkata" for f in api.semantic.get_facts())

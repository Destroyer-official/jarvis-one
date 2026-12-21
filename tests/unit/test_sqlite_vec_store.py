from __future__ import annotations

import importlib.util
import sys
from types import SimpleNamespace

import pytest

from jarvis_one.memory import sqlite_vec_store
from jarvis_one.memory.sqlite_vec_store import (
    PersistentVectorClient,
    SQLiteVecClient,
    sqlite_vec_db_path,
)


def test_sqlite_vec_round_trip_filters_and_cosine_recall(tmp_path):
    client = SQLiteVecClient(tmp_path / "archival")
    collection = client.get_or_create_collection(
        "conversations",
        metadata={"hnsw:space": "cosine"},
    )
    collection.add(
        ids=["same", "nearby", "other"],
        embeddings=[[1.0, 0.0, 0.0], [0.9, 0.1, 0.0], [0.0, 0.0, 1.0]],
        documents=["first", "second", "third"],
        metadatas=[{"wing": "global"}, {"wing": "project"}, {"wing": "global"}],
    )

    results = collection.query(
        query_embeddings=[[1.0, 0.0, 0.0]],
        n_results=3,
        where={"wing": "global"},
    )
    assert results["ids"] == [["same", "other"]]
    assert results["distances"][0][0] == pytest.approx(0.0, abs=1e-6)

    read_back = collection.get(ids=["nearby"], include=["documents", "metadatas", "embeddings"])
    assert read_back == {
        "ids": ["nearby"],
        "documents": ["second"],
        "metadatas": [{"wing": "project"}],
        "embeddings": [[pytest.approx(0.9), pytest.approx(0.1), pytest.approx(0.0)]],
    }

    collection.update(ids=["nearby"], metadatas=[{"wing": "global", "updated": True}])
    assert collection.get(where={"updated": True})["ids"] == ["nearby"]
    collection.delete(ids=["same"])
    assert collection.count() == 2


def test_sqlite_vec_persists_and_only_activates_after_verified_marker(tmp_path, monkeypatch):
    source = tmp_path / "legacy"
    source.mkdir()
    (source / "chroma.sqlite3").write_bytes(b"legacy marker")
    first = SQLiteVecClient(source)
    collection = first.get_or_create_collection("episodic", metadata={"hnsw:space": "cosine"})
    collection.add(ids=["episode"], embeddings=[[1.0, 0.0]], documents=["remember"])

    monkeypatch.setitem(
        sys.modules,
        "chromadb",
        SimpleNamespace(PersistentClient=lambda **_: object()),
    )
    monkeypatch.setattr(sqlite_vec_store.importlib.util, "find_spec", lambda name: object() if name == "chromadb" else None)
    client = PersistentVectorClient(source)
    assert client.backend == "chromadb-legacy"

    reopened = SQLiteVecClient(source)
    assert reopened.get_collection("episodic").get()["ids"] == ["episode"]
    assert sqlite_vec_db_path(source).is_file()
    reopened.mark_migration_complete(
        {"source_key": str(source.resolve()), "collections": {"episodic": {"count": 1}}}
    )
    activated = PersistentVectorClient(source)
    assert activated.backend == "sqlite-vec"
    assert activated.get_collection("episodic").get()["ids"] == ["episode"]


@pytest.mark.skipif(importlib.util.find_spec("chromadb") is None, reason="legacy Chroma is optional")
def test_chroma_export_preserves_records_and_stays_staged(tmp_path):
    import chromadb

    from scripts.dev.migrate_chroma_sqlite_vec import migrate_store

    source_path = tmp_path / "source"
    source = chromadb.PersistentClient(path=str(source_path))
    collection = source.get_or_create_collection(
        name="sample",
        metadata={"hnsw:space": "cosine"},
    )
    collection.add(
        ids=["a", "b", "c"],
        embeddings=[[1.0, 0.0], [0.0, 1.0], [-1.0, 0.0]],
        documents=["one", "two", "three"],
        metadatas=[{"label": "a"}, {"label": "b"}, {"label": "c"}],
    )

    manifest = migrate_store(source_path, page_size=2, minimum_recall=1.0)
    assert manifest["collections"]["sample"]["count"] == 3
    assert manifest["collections"]["sample"]["recall_at_10"] == 1.0
    assert not SQLiteVecClient(source_path).migration_complete()
    sqlite_collection = SQLiteVecClient(source_path).get_collection("sample")
    assert sqlite_collection.get(include=["documents", "metadatas"]) == {
        "ids": ["a", "b", "c"],
        "documents": ["one", "two", "three"],
        "metadatas": [{"label": "a"}, {"label": "b"}, {"label": "c"}],
    }


def test_sqlite_vec_rejects_invalid_vectors_and_duplicate_ids(tmp_path):
    collection = SQLiteVecClient(tmp_path / "store").get_or_create_collection(
        "test",
        metadata={"hnsw:space": "cosine"},
    )
    with pytest.raises(ValueError, match="non-zero norm"):
        collection.add(ids=["zero"], embeddings=[[0.0, 0.0]])
    collection.add(ids=["valid"], embeddings=[[1.0, 0.0]])
    with pytest.raises(ValueError, match="already exists"):
        collection.add(ids=["valid"], embeddings=[[0.0, 1.0]])


def test_sqlite_vec_preserves_l2_metric_for_legacy_collections(tmp_path):
    collection = SQLiteVecClient(tmp_path / "store").get_or_create_collection(
        "legacy",
        metadata={"hnsw:space": "l2"},
    )
    collection.add(
        ids=["same-direction-far", "near"],
        embeddings=[[4.0, 0.0], [1.0, 0.0]],
        documents=["far", "near"],
    )
    results = collection.query(query_embeddings=[[0.0, 0.0]], n_results=2)
    assert results["ids"] == [["near", "same-direction-far"]]
    assert results["distances"][0] == pytest.approx([1.0, 4.0])

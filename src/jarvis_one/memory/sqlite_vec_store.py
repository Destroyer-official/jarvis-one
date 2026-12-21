"""SQLite WAL-backed vector storage using sqlite-vec.

Legacy Chroma stores remain the exclusive backend until an import has been
verified and explicitly activated. A process never dual-reads or dual-writes
the two stores.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import sqlite3
import struct
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Mapping, Optional, Sequence


class LegacyVectorMigrationRequired(RuntimeError):
    """Raised when a Chroma store exists but neither migration nor fallback is available."""


def sqlite_vec_db_path(persist_directory: str | Path) -> Path:
    """Return the deterministic SQLite-vector database path for a legacy store."""
    source = Path(persist_directory).expanduser().resolve()
    return source.with_name(f"{source.name}.sqlite-vec.db")


def _import_is_complete(db_path: Path, source_key: str) -> bool:
    if not db_path.is_file():
        return False
    try:
        with sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True) as conn:
            row = conn.execute(
                "SELECT 1 FROM vector_imports WHERE source_key = ? AND completed_at IS NOT NULL",
                (source_key,),
            ).fetchone()
        return row is not None
    except sqlite3.Error:
        return False


def _safe_identifier(value: str) -> str:
    return "vec_" + hashlib.sha256(value.encode("utf-8")).hexdigest()[:20]


def _pack_vector(vector: Sequence[float]) -> bytes:
    values = [float(value) for value in vector]
    if not values:
        raise ValueError("embedding must not be empty")
    if not all(math.isfinite(value) for value in values):
        raise ValueError("embedding contains a non-finite value")
    return struct.pack(f"<{len(values)}f", *values)


def _unpack_vector(payload: bytes) -> list[float]:
    if len(payload) % 4:
        raise ValueError("stored float32 vector has an invalid byte length")
    count = len(payload) // 4
    return list(struct.unpack(f"<{count}f", payload))


def _json_metadata(value: Optional[Mapping[str, Any]]) -> str:
    return json.dumps(dict(value or {}), sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _matches_metadata(metadata: Mapping[str, Any], expression: Optional[Mapping[str, Any]]) -> bool:
    if not expression:
        return True
    for key, expected in expression.items():
        if key == "$and":
            if not isinstance(expected, list) or not all(_matches_metadata(metadata, part) for part in expected):
                return False
            continue
        if key == "$or":
            if not isinstance(expected, list) or not any(_matches_metadata(metadata, part) for part in expected):
                return False
            continue
        actual = metadata.get(key)
        if isinstance(expected, Mapping):
            for operator, operand in expected.items():
                if operator == "$eq" and actual != operand:
                    return False
                if operator == "$ne" and actual == operand:
                    return False
                if operator == "$gt" and not (actual is not None and actual > operand):
                    return False
                if operator == "$gte" and not (actual is not None and actual >= operand):
                    return False
                if operator == "$lt" and not (actual is not None and actual < operand):
                    return False
                if operator == "$lte" and not (actual is not None and actual <= operand):
                    return False
                if operator == "$in" and actual not in operand:
                    return False
                if operator == "$nin" and actual in operand:
                    return False
                if operator not in {"$eq", "$ne", "$gt", "$gte", "$lt", "$lte", "$in", "$nin"}:
                    raise ValueError(f"unsupported metadata filter operator: {operator}")
        elif actual != expected:
            return False
    return True


def _matches_document(document: Optional[str], expression: Optional[Mapping[str, Any]]) -> bool:
    if not expression:
        return True
    text = document or ""
    for operator, value in expression.items():
        if operator == "$contains" and str(value) not in text:
            return False
        if operator == "$not_contains" and str(value) in text:
            return False
        if operator == "$and":
            if not isinstance(value, list) or not all(_matches_document(text, item) for item in value):
                return False
        elif operator == "$or":
            if not isinstance(value, list) or not any(_matches_document(text, item) for item in value):
                return False
        elif operator not in {"$contains", "$not_contains", "$and", "$or"}:
            raise ValueError(f"unsupported document filter operator: {operator}")
    return True


class SQLiteVecCollection:
    """A small Chroma-compatible collection surface over a vec0 table."""

    def __init__(self, client: "SQLiteVecClient", name: str, metadata: Optional[dict[str, Any]] = None) -> None:
        self.client = client
        self.name = str(name)
        self.metadata = dict(metadata or {})

    def _index_table(self, dimension: int) -> str:
        if dimension < 1:
            raise ValueError("embedding dimension must be positive")
        return f"{_safe_identifier(self.name)}_{dimension}"

    def _ensure_index(self, conn: sqlite3.Connection, dimension: int) -> str:
        table = self._index_table(dimension)
        metric = str(self.metadata.get("hnsw:space", "l2")).lower()
        if metric not in {"cosine", "l2", "l1"}:
            raise ValueError(f"unsupported vector distance metric: {metric}")
        conn.execute(
            f"CREATE VIRTUAL TABLE IF NOT EXISTS {table} USING vec0("
            f"embedding float[{int(dimension)}] distance_metric={metric})"
        )
        return table

    def _rows(
        self,
        conn: sqlite3.Connection,
        *,
        where: Optional[Mapping[str, Any]] = None,
        where_document: Optional[Mapping[str, Any]] = None,
    ) -> list[sqlite3.Row]:
        rows = conn.execute(
            "SELECT vector_id, item_id, document, metadata_json, dimension "
            "FROM vector_items WHERE collection = ? ORDER BY vector_id",
            (self.name,),
        ).fetchall()
        selected = []
        for row in rows:
            metadata = json.loads(row["metadata_json"])
            if _matches_metadata(metadata, where) and _matches_document(row["document"], where_document):
                selected.append(row)
        return selected

    @staticmethod
    def _values(items: Any, *, count: int, field: str, default: Any) -> list[Any]:
        if items is None:
            return [default for _ in range(count)]
        values = list(items)
        if len(values) != count:
            raise ValueError(f"{field} length does not match ids length")
        return values

    def _write_batch(
        self,
        *,
        ids: Sequence[str],
        documents: Optional[Sequence[Optional[str]]],
        metadatas: Optional[Sequence[Optional[Mapping[str, Any]]]],
        embeddings: Sequence[Sequence[float]],
        replace: bool,
    ) -> None:
        ids = [str(item_id) for item_id in ids]
        if len(set(ids)) != len(ids):
            raise ValueError("ids must be unique within a batch")
        count = len(ids)
        docs = self._values(documents, count=count, field="documents", default=None)
        metas = self._values(metadatas, count=count, field="metadatas", default={})
        vectors = self._values(embeddings, count=count, field="embeddings", default=[])
        prepared = []
        for item_id, document, metadata, vector in zip(ids, docs, metas, vectors):
            if document is not None and not isinstance(document, str):
                raise TypeError("documents must be strings or None")
            packed = _pack_vector(vector)
            if (
                str(self.metadata.get("hnsw:space", "l2")).lower() == "cosine"
                and not any(float(value) != 0.0 for value in vector)
            ):
                raise ValueError("embedding must have a non-zero norm for cosine distance")
            prepared.append((item_id, document, _json_metadata(metadata), len(packed) // 4, packed))

        with self.client._connect() as conn:
            for item_id, document, metadata_json, dimension, packed in prepared:
                existing = conn.execute(
                    "SELECT vector_id, dimension FROM vector_items WHERE collection = ? AND item_id = ?",
                    (self.name, item_id),
                ).fetchone()
                if existing and not replace:
                    raise ValueError(f"ID already exists: {item_id}")
                if existing:
                    old_index = self._index_table(int(existing["dimension"]))
                    conn.execute(f"DELETE FROM {old_index} WHERE rowid = ?", (int(existing["vector_id"]),))
                    conn.execute("DELETE FROM vector_items WHERE vector_id = ?", (int(existing["vector_id"]),))
                cur = conn.execute(
                    "INSERT INTO vector_items (collection, item_id, document, metadata_json, dimension) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (self.name, item_id, document, metadata_json, dimension),
                )
                vector_id = int(cur.lastrowid)
                index = self._ensure_index(conn, dimension)
                conn.execute(
                    f"INSERT INTO {index}(rowid, embedding) VALUES (?, ?)",
                    (vector_id, packed),
                )

    def add(
        self,
        *,
        ids: Sequence[str],
        embeddings: Sequence[Sequence[float]],
        documents: Optional[Sequence[Optional[str]]] = None,
        metadatas: Optional[Sequence[Optional[Mapping[str, Any]]]] = None,
        **_: Any,
    ) -> None:
        self._write_batch(ids=ids, documents=documents, metadatas=metadatas, embeddings=embeddings, replace=False)

    def upsert(
        self,
        *,
        ids: Sequence[str],
        embeddings: Sequence[Sequence[float]],
        documents: Optional[Sequence[Optional[str]]] = None,
        metadatas: Optional[Sequence[Optional[Mapping[str, Any]]]] = None,
        **_: Any,
    ) -> None:
        self._write_batch(ids=ids, documents=documents, metadatas=metadatas, embeddings=embeddings, replace=True)

    def update(
        self,
        *,
        ids: Sequence[str],
        embeddings: Optional[Sequence[Sequence[float]]] = None,
        documents: Optional[Sequence[Optional[str]]] = None,
        metadatas: Optional[Sequence[Optional[Mapping[str, Any]]]] = None,
        **_: Any,
    ) -> None:
        for idx, item_id in enumerate(ids):
            if embeddings is not None and len(embeddings) != len(ids):
                raise ValueError("embeddings length does not match ids length")
            if documents is not None and len(documents) != len(ids):
                raise ValueError("documents length does not match ids length")
            if metadatas is not None and len(metadatas) != len(ids):
                raise ValueError("metadatas length does not match ids length")
            current = self.get(ids=[str(item_id)], include=["documents", "metadatas", "embeddings"])
            if not current["ids"]:
                continue
            vector = embeddings[idx] if embeddings is not None else current["embeddings"][0]
            document = documents[idx] if documents is not None else current["documents"][0]
            metadata = metadatas[idx] if metadatas is not None else current["metadatas"][0]
            self.upsert(ids=[str(item_id)], embeddings=[vector], documents=[document], metadatas=[metadata])

    def count(self) -> int:
        with self.client._connect() as conn:
            row = conn.execute("SELECT COUNT(*) FROM vector_items WHERE collection = ?", (self.name,)).fetchone()
        return int(row[0])

    def get(
        self,
        *,
        ids: Optional[Sequence[str]] = None,
        where: Optional[Mapping[str, Any]] = None,
        where_document: Optional[Mapping[str, Any]] = None,
        limit: Optional[int] = None,
        offset: int = 0,
        include: Optional[Sequence[str]] = None,
    ) -> dict[str, Any]:
        requested = set(include) if include is not None else {"documents", "metadatas"}
        unsupported = requested - {"documents", "metadatas", "embeddings"}
        if unsupported:
            raise ValueError(f"unsupported get include fields: {sorted(unsupported)}")
        with self.client._connect() as conn:
            rows = self._rows(conn, where=where, where_document=where_document)
            if ids is not None:
                requested_ids = {str(item_id) for item_id in ids}
                rows = [row for row in rows if row["item_id"] in requested_ids]
            start = max(0, int(offset or 0))
            rows = rows[start : start + max(0, int(limit))] if limit is not None else rows[start:]
            result: dict[str, Any] = {"ids": [row["item_id"] for row in rows]}
            if "documents" in requested:
                result["documents"] = [row["document"] for row in rows]
            if "metadatas" in requested:
                result["metadatas"] = [json.loads(row["metadata_json"]) for row in rows]
            if "embeddings" in requested:
                result["embeddings"] = []
                for row in rows:
                    table = self._index_table(int(row["dimension"]))
                    vector = conn.execute(
                        f"SELECT embedding FROM {table} WHERE rowid = ?",
                        (int(row["vector_id"]),),
                    ).fetchone()
                    result["embeddings"].append(_unpack_vector(vector[0]))
            return result

    def query(
        self,
        *,
        query_embeddings: Sequence[Sequence[float]],
        n_results: int = 10,
        where: Optional[Mapping[str, Any]] = None,
        where_document: Optional[Mapping[str, Any]] = None,
        include: Optional[Sequence[str]] = None,
        **_: Any,
    ) -> dict[str, Any]:
        requested = set(include) if include is not None else {"documents", "metadatas", "distances"}
        unsupported = requested - {"documents", "metadatas", "distances", "embeddings"}
        if unsupported:
            raise ValueError(f"unsupported query include fields: {sorted(unsupported)}")
        query_vectors = [_pack_vector(vector) for vector in query_embeddings]
        if str(self.metadata.get("hnsw:space", "l2")).lower() == "cosine":
            if any(not any(value != 0.0 for value in struct.unpack(f"<{len(vector) // 4}f", vector)) for vector in query_vectors):
                raise ValueError("query embedding must have a non-zero norm for cosine distance")
        query_dims = [len(vector) // 4 for vector in query_vectors]
        batch: dict[str, list[list[Any]]] = {
            "ids": [],
            "documents": [],
            "metadatas": [],
            "distances": [],
            "embeddings": [],
        }
        with self.client._connect() as conn:
            for packed, dimension in zip(query_vectors, query_dims):
                if n_results <= 0:
                    batch["ids"].append([])
                    batch["documents"].append([])
                    batch["metadatas"].append([])
                    batch["distances"].append([])
                    batch["embeddings"].append([])
                    continue
                table = self._index_table(dimension)
                exists = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                    (table,),
                ).fetchone()
                candidates: list[tuple[int, float]] = []
                if exists:
                    # Exhaustive KNN allows metadata and text filters to be applied
                    # without returning too few results after post-filtering.
                    candidates = [
                        (int(row["rowid"]), float(row["distance"]))
                        for row in conn.execute(
                            f"SELECT rowid, distance FROM {table} "
                            "WHERE embedding MATCH ? AND k = ("
                            "SELECT COUNT(*) FROM vector_items WHERE collection = ? AND dimension = ?) "
                            "ORDER BY distance",
                            (packed, self.name, dimension),
                        )
                    ]
                ids: list[Any] = []
                docs: list[Any] = []
                metas: list[Any] = []
                distances: list[Any] = []
                embeddings: list[Any] = []
                for vector_id, distance in candidates:
                    row = conn.execute(
                        "SELECT item_id, document, metadata_json, dimension FROM vector_items "
                        "WHERE vector_id = ? AND collection = ?",
                        (vector_id, self.name),
                    ).fetchone()
                    if row is None:
                        continue
                    metadata = json.loads(row["metadata_json"])
                    if not _matches_metadata(metadata, where) or not _matches_document(row["document"], where_document):
                        continue
                    ids.append(row["item_id"])
                    docs.append(row["document"])
                    metas.append(metadata)
                    distances.append(distance)
                    if "embeddings" in requested:
                        idx = self._index_table(int(row["dimension"]))
                        vector_row = conn.execute(
                            f"SELECT embedding FROM {idx} WHERE rowid = ?",
                            (vector_id,),
                        ).fetchone()
                        embeddings.append(_unpack_vector(vector_row[0]))
                    if len(ids) >= max(0, int(n_results)):
                        break
                batch["ids"].append(ids)
                batch["documents"].append(docs)
                batch["metadatas"].append(metas)
                batch["distances"].append(distances)
                batch["embeddings"].append(embeddings)
        result = {"ids": batch["ids"]}
        for field in ("documents", "metadatas", "distances", "embeddings"):
            if field in requested:
                result[field] = batch[field]
        return result

    def delete(
        self,
        *,
        ids: Optional[Sequence[str]] = None,
        where: Optional[Mapping[str, Any]] = None,
        where_document: Optional[Mapping[str, Any]] = None,
        **_: Any,
    ) -> None:
        with self.client._connect() as conn:
            rows = self._rows(conn, where=where, where_document=where_document)
            if ids is not None:
                selected = {str(item_id) for item_id in ids}
                rows = [row for row in rows if row["item_id"] in selected]
            for row in rows:
                table = self._index_table(int(row["dimension"]))
                conn.execute(f"DELETE FROM {table} WHERE rowid = ?", (int(row["vector_id"]),))
                conn.execute("DELETE FROM vector_items WHERE vector_id = ?", (int(row["vector_id"]),))


class SQLiteVecClient:
    """Persistent vector client sharing an SQLite WAL database per source store."""

    def __init__(self, persist_directory: str | Path) -> None:
        self.persist_directory = Path(persist_directory).expanduser().resolve()
        self.path = sqlite_vec_db_path(self.persist_directory)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        import sqlite_vec

        conn = sqlite3.connect(str(self.path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=30000")
            conn.enable_load_extension(True)
            sqlite_vec.load(conn)
            conn.enable_load_extension(False)
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _initialize(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS vector_items (
                    vector_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    collection TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    document TEXT,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    dimension INTEGER NOT NULL,
                    UNIQUE(collection, item_id)
                );
                CREATE INDEX IF NOT EXISTS idx_vector_items_collection
                    ON vector_items(collection, vector_id);
                CREATE TABLE IF NOT EXISTS vector_collections (
                    name TEXT PRIMARY KEY,
                    metadata_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE IF NOT EXISTS vector_imports (
                    source_key TEXT PRIMARY KEY,
                    manifest_json TEXT NOT NULL,
                    completed_at TEXT
                );
                """
            )

    def _collection(self, name: str, metadata: Optional[Mapping[str, Any]] = None) -> SQLiteVecCollection:
        if not str(name).strip():
            raise ValueError("collection name must not be empty")
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT metadata_json FROM vector_collections WHERE name = ?",
                (str(name),),
            ).fetchone()
            if existing is None:
                conn.execute(
                    "INSERT INTO vector_collections(name, metadata_json) VALUES (?, ?)",
                    (str(name), _json_metadata(metadata)),
                )
                stored_metadata = dict(metadata or {})
            else:
                stored_metadata = json.loads(existing["metadata_json"])
        return SQLiteVecCollection(self, str(name), stored_metadata)

    def get_or_create_collection(self, name: str, metadata: Optional[dict[str, Any]] = None, **_: Any) -> SQLiteVecCollection:
        return self._collection(name, metadata)

    def create_collection(self, name: str, metadata: Optional[dict[str, Any]] = None, **_: Any) -> SQLiteVecCollection:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO vector_collections(name, metadata_json) VALUES (?, ?)",
                (str(name), _json_metadata(metadata)),
            )
        return SQLiteVecCollection(self, str(name), dict(metadata or {}))

    def get_collection(self, name: str, **_: Any) -> SQLiteVecCollection:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT metadata_json FROM vector_collections WHERE name = ?",
                (str(name),),
            ).fetchone()
        if row is None:
            raise KeyError(f"collection not found: {name}")
        return SQLiteVecCollection(self, str(name), json.loads(row["metadata_json"]))

    def list_collections(self) -> list[SQLiteVecCollection]:
        with self._connect() as conn:
            rows = conn.execute("SELECT name, metadata_json FROM vector_collections ORDER BY name").fetchall()
        return [
            SQLiteVecCollection(self, row["name"], json.loads(row["metadata_json"]))
            for row in rows
        ]

    def delete_collection(self, name: str) -> None:
        collection = self.get_collection(name)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT dimension FROM vector_items WHERE collection = ?",
                (str(name),),
            ).fetchall()
            for row in rows:
                table = collection._index_table(int(row["dimension"]))
                conn.execute(f"DROP TABLE IF EXISTS {table}")
            conn.execute("DELETE FROM vector_items WHERE collection = ?", (str(name),))
            conn.execute("DELETE FROM vector_collections WHERE name = ?", (str(name),))

    def migration_complete(self, source_key: Optional[str] = None) -> bool:
        key = source_key or str(self.persist_directory)
        return _import_is_complete(self.path, key)

    def mark_migration_complete(self, manifest: Mapping[str, Any]) -> None:
        source_key = str(manifest.get("source_key") or self.persist_directory)
        payload = json.dumps(dict(manifest), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        completed_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO vector_imports(source_key, manifest_json, completed_at) VALUES (?, ?, ?) "
                "ON CONFLICT(source_key) DO UPDATE SET manifest_json = excluded.manifest_json, "
                "completed_at = excluded.completed_at",
                (source_key, payload, completed_at),
            )

    def import_manifest(self, source_key: Optional[str] = None) -> Optional[dict[str, Any]]:
        key = source_key or str(self.persist_directory)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT manifest_json FROM vector_imports WHERE source_key = ? AND completed_at IS NOT NULL",
                (key,),
            ).fetchone()
        return json.loads(row["manifest_json"]) if row else None


class PersistentVectorClient:
    """Choose one backend per store: verified SQLite, legacy Chroma, or new SQLite."""

    def __init__(self, persist_directory: str | Path) -> None:
        self.persist_directory = Path(persist_directory).expanduser().resolve()
        self.sqlite_path = sqlite_vec_db_path(self.persist_directory)
        source_key = str(self.persist_directory)
        legacy_db = self.persist_directory / "chroma.sqlite3"
        if _import_is_complete(self.sqlite_path, source_key):
            self.backend = "sqlite-vec"
            self._client: Any = SQLiteVecClient(self.persist_directory)
        elif legacy_db.is_file():
            if importlib.util.find_spec("chromadb") is not None:
                import chromadb

                self.backend = "chromadb-legacy"
                self._client = chromadb.PersistentClient(path=str(self.persist_directory))
            else:
                raise LegacyVectorMigrationRequired(
                    f"Chroma data exists at {self.persist_directory}; run "
                    "scripts/dev/migrate_chroma_sqlite_vec.py before starting without Chroma."
                )
        else:
            self.backend = "sqlite-vec"
            self._client = SQLiteVecClient(self.persist_directory)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)

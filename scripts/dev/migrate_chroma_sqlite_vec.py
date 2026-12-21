#!/usr/bin/env python3
"""Stage and verify a Chroma store in SQLite/ sqlite-vec.

Staging never changes the active backend. Use --activate only after stopping
all writers and confirming that the source store is quiescent.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from jarvis_one.memory.sqlite_vec_store import (  # noqa: E402
    SQLiteVecClient,
    _pack_vector,
    sqlite_vec_db_path,
)


def _record_bytes(item_id: str, document: Any, metadata: Any, embedding: Sequence[float]) -> bytes:
    parts = (
        item_id.encode("utf-8"),
        json.dumps(document, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8"),
        json.dumps(metadata or {}, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8"),
        _pack_vector(embedding),
    )
    return b"".join(len(part).to_bytes(8, "little") + part for part in parts)


def _digest(records: Iterable[tuple[str, Any, Any, Sequence[float]]]) -> str:
    hasher = hashlib.sha256()
    for item_id, document, metadata, embedding in sorted(records, key=lambda record: record[0]):
        hasher.update(_record_bytes(item_id, document, metadata, embedding))
    return hasher.hexdigest()


def _collection_metadata(collection: Any) -> dict[str, Any]:
    metadata = getattr(collection, "metadata", None)
    if metadata is None:
        return {}
    return dict(metadata)


def _read_collection(collection: Any, page_size: int) -> list[tuple[str, Any, Any, list[float]]]:
    expected_count = int(collection.count())
    records: list[tuple[str, Any, Any, list[float]]] = []
    seen: set[str] = set()
    offset = 0
    while True:
        payload = collection.get(
            limit=page_size,
            offset=offset,
            include=["embeddings", "documents", "metadatas"],
        )
        raw_ids = payload.get("ids")
        ids = list(raw_ids) if raw_ids is not None else []
        if not ids:
            break
        raw_documents = payload.get("documents")
        raw_metadatas = payload.get("metadatas")
        raw_embeddings = payload.get("embeddings")
        documents = list(raw_documents) if raw_documents is not None else [None] * len(ids)
        metadatas = list(raw_metadatas) if raw_metadatas is not None else [{}] * len(ids)
        embeddings = list(raw_embeddings) if raw_embeddings is not None else []
        if not (len(ids) == len(documents) == len(metadatas) == len(embeddings)):
            raise RuntimeError(f"{collection.name}: source page fields have different lengths")
        for item_id, document, metadata, embedding in zip(ids, documents, metadatas, embeddings):
            item_id = str(item_id)
            if item_id in seen:
                raise RuntimeError(f"{collection.name}: duplicate ID while reading source: {item_id}")
            seen.add(item_id)
            values = [float(value) for value in embedding]
            if not values or not all(math.isfinite(value) for value in values):
                raise RuntimeError(f"{collection.name}/{item_id}: invalid embedding")
            records.append((item_id, document, metadata or {}, values))
        offset += len(ids)
    final_count = int(collection.count())
    if len(records) != expected_count or final_count != expected_count:
        raise RuntimeError(
            f"{collection.name}: source changed during export "
            f"(before={expected_count}, read={len(records)}, after={final_count})"
        )
    return records


def _verify_target(
    collection: Any,
    target_collection: Any,
    source_records: Sequence[tuple[str, Any, Any, Sequence[float]]],
    page_size: int,
) -> tuple[str, str, float]:
    target_records: list[tuple[str, Any, Any, list[float]]] = []
    offset = 0
    while True:
        payload = target_collection.get(
            limit=page_size,
            offset=offset,
            include=["embeddings", "documents", "metadatas"],
        )
        ids = list(payload.get("ids") or [])
        if not ids:
            break
        target_records.extend(
            (str(item_id), document, metadata or {}, [float(value) for value in embedding])
            for item_id, document, metadata, embedding in zip(
                ids,
                payload["documents"],
                payload["metadatas"],
                payload["embeddings"],
            )
        )
        offset += len(ids)

    source_hash = _digest(source_records)
    target_hash = _digest(target_records)
    if source_hash != target_hash or len(source_records) != len(target_records):
        raise RuntimeError(
            f"{collection.name}: exact data verification failed "
            f"(source={len(source_records)}, target={len(target_records)}, "
            f"source_sha256={source_hash}, target_sha256={target_hash})"
        )

    if not source_records:
        return source_hash, target_hash, 1.0
    sample_indexes = sorted({0, len(source_records) // 2, len(source_records) - 1})
    k = min(10, len(source_records))
    recalls = []
    for idx in sample_indexes:
        query_vector = source_records[idx][3]
        source_result = collection.query(query_embeddings=[query_vector], n_results=k)
        target_result = target_collection.query(query_embeddings=[query_vector], n_results=k)
        source_ids = set(source_result["ids"][0])
        target_ids = set(target_result["ids"][0])
        recalls.append(len(source_ids & target_ids) / max(1, len(source_ids)))
    recall_at_k = sum(recalls) / len(recalls)
    return source_hash, target_hash, recall_at_k


def migrate_store(
    source_path: Path,
    *,
    page_size: int = 256,
    minimum_recall: float = 0.95,
    activate: bool = False,
    confirm_quiesced: bool = False,
) -> dict[str, Any]:
    if page_size < 1:
        raise ValueError("page size must be positive")
    if not 0.0 <= minimum_recall <= 1.0:
        raise ValueError("minimum recall must be between 0 and 1")
    if activate and not confirm_quiesced:
        raise ValueError("--activate requires --confirm-quiesced")

    source_path = source_path.expanduser().resolve()
    legacy_db = source_path / "chroma.sqlite3"
    if not legacy_db.is_file():
        raise FileNotFoundError(f"Chroma database not found: {legacy_db}")
    try:
        import chromadb
    except ImportError as exc:
        raise RuntimeError("Chroma is required to read the legacy source; install requirements/legacy-chroma.txt") from exc

    source = chromadb.PersistentClient(path=str(source_path))
    destination = SQLiteVecClient(source_path)
    collections = source.list_collections()
    manifest: dict[str, Any] = {
        "format": 1,
        "source_key": str(source_path),
        "source_path": str(source_path),
        "target_path": str(sqlite_vec_db_path(source_path)),
        "collections": {},
    }

    for source_collection in collections:
        name = str(source_collection.name)
        metadata = _collection_metadata(source_collection)
        metric = str(metadata.get("hnsw:space", "l2")).lower()
        if metric not in {"cosine", "l2", "l1"}:
            raise RuntimeError(f"{name}: unsupported Chroma distance metric: {metric}")
        source_records = _read_collection(source_collection, page_size)
        target_collection = destination.get_or_create_collection(name=name, metadata=metadata)
        for start in range(0, len(source_records), page_size):
            page = source_records[start : start + page_size]
            target_collection.upsert(
                ids=[item[0] for item in page],
                documents=[item[1] for item in page],
                metadatas=[item[2] for item in page],
                embeddings=[item[3] for item in page],
            )
        source_hash, target_hash, recall_at_k = _verify_target(
            source_collection,
            target_collection,
            source_records,
            page_size,
        )
        if recall_at_k < minimum_recall:
            raise RuntimeError(
                f"{name}: recall parity {recall_at_k:.4f} is below required "
                f"{minimum_recall:.4f}; target remains staged and inactive"
            )
        manifest["collections"][name] = {
            "count": len(source_records),
            "dimension_counts": _dimension_counts(source_records),
            "metadata": metadata,
            "sha256": source_hash,
            "recall_at_10": recall_at_k,
        }
        print(
            f"{source_path.name}/{name}: {len(source_records)} rows, "
            f"exact SHA-256 verified, recall@10={recall_at_k:.4f}"
        )

    if activate:
        destination.mark_migration_complete(manifest)
        print("Migration activated. Start the application only after all old writers are stopped.")
    else:
        print("Migration staged only; Chroma remains the active backend.")
        print("After stopping all writers, rerun with --activate --confirm-quiesced.")
    return manifest


def _dimension_counts(records: Sequence[tuple[str, Any, Any, Sequence[float]]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in records:
        dimension = str(len(item[3]))
        counts[dimension] = counts.get(dimension, 0) + 1
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "source",
        type=Path,
        help="Chroma store directory, or parent directory when --discover is used",
    )
    parser.add_argument(
        "--discover",
        action="store_true",
        help="find and migrate every chroma.sqlite3 below the source directory",
    )
    parser.add_argument("--page-size", type=int, default=256)
    parser.add_argument("--minimum-recall", type=float, default=0.95)
    parser.add_argument(
        "--activate",
        action="store_true",
        help="make verified SQLite data the selected backend (requires --confirm-quiesced)",
    )
    parser.add_argument(
        "--confirm-quiesced",
        action="store_true",
        help="confirm all application processes writing to this Chroma store are stopped",
    )
    args = parser.parse_args()
    try:
        if args.discover:
            if not args.source.is_dir():
                raise NotADirectoryError(args.source)
            stores = sorted(path.parent for path in args.source.rglob("chroma.sqlite3"))
            if not stores:
                raise FileNotFoundError(f"no Chroma databases found below {args.source}")
        else:
            stores = [args.source]
        manifests = []
        for store in stores:
            manifests.append(migrate_store(
                store,
                page_size=args.page_size,
                minimum_recall=args.minimum_recall,
                activate=args.activate and not args.discover,
                confirm_quiesced=args.confirm_quiesced and not args.discover,
            ))
        if args.discover and args.activate:
            for manifest in manifests:
                SQLiteVecClient(manifest["source_path"]).mark_migration_complete(manifest)
            print(f"Activated {len(manifests)} verified stores after all discovery checks passed.")
    except Exception as exc:
        print(f"Migration failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

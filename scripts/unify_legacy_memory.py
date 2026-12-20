#!/usr/bin/env python3
"""Idempotent unification of legacy JARVIS ONE memory stores into the shared brain.

Actions performed safely (zero hard deletes):
  1. Ensure `PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000;` on:
       - `data/memory/episodic.sqlite`
       - `data/memory/semantic.sqlite`
       - `data/memory/procedural.sqlite`
       - `data/logs/audit.sqlite`
       - `data/worklists/worklists.sqlite`
       - `data/memory/biomimetic.sqlite`
  2. Import verified `semantic.sqlite` facts (`network="world"`, `wing="global_user"`,
     `trust_ring=0`) and corresponding HGP triples into `biomimetic.sqlite`,
     deduplicated by SHA-256 `content_hash`.
  3. Import verified `procedural.sqlite` procedures and reflexion rules
     (`network="opinion"`, `wing="global_user"`, `trust_ring=1`) into
     `biomimetic.sqlite`, deduplicated by `content_hash`.
  4. Verify and preserve ALL vectors in `data/memory/archival_chroma` (untouched).
  5. Tag legacy test error entries (`"Bob"` / `"[No local model backend is available]"`)
     in `data/memory/episodic_chroma` as `quarantined=true` without hard-deleting.

Usage:
    python scripts/unify_legacy_memory.py --dry-run
    python scripts/unify_legacy_memory.py --apply
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from jarvis_one.platform.biomimetic_memory import (
    BiomimeticMemory,
    DEFAULT_WING,
    TRUST_RING_OWNER,
    TRUST_RING_WORKER,
    _compute_content_hash,
)

LEGACY_ERROR_MARKERS = (
    "my name is bob",
    "[no local model backend is available]",
    "no chat backend available",
)

OPERATIONAL_DBS = (
    "data/memory/episodic.sqlite",
    "data/memory/semantic.sqlite",
    "data/memory/procedural.sqlite",
    "data/logs/audit.sqlite",
    "data/worklists/worklists.sqlite",
    "data/memory/biomimetic.sqlite",
)


def _is_legacy_error_doc(text: str) -> bool:
    low = str(text or "").lower()
    if any(m in low for m in LEGACY_ERROR_MARKERS):
        return True
    # Match standalone legacy test persona "Bob" in greeting/name test payloads.
    if "hello, my name is bob" in low or "i am bob" in low:
        return True
    return False


def _ensure_wal(db_path: Path, *, apply: bool) -> dict[str, Any]:
    if not db_path.is_file():
        return {"path": str(db_path), "exists": False}
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    try:
        before = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        after = before
        if apply:
            after = str(conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]).lower()
            conn.execute("PRAGMA busy_timeout=5000")
            conn.commit()
        return {"path": str(db_path), "exists": True, "before": before, "after": after}
    finally:
        conn.close()


def _count_archival_vectors(chroma_sqlite: Path) -> dict[str, Any]:
    if not chroma_sqlite.is_file():
        return {"exists": False, "total": 0, "by_collection": {}}
    conn = sqlite3.connect(str(chroma_sqlite), timeout=10.0)
    try:
        rows = conn.execute(
            """
            SELECT c.name, COUNT(e.id)
            FROM collections c
            LEFT JOIN segments s ON s.collection = c.id
            LEFT JOIN embeddings e ON e.segment_id = s.id
            GROUP BY c.name
            """
        ).fetchall()
        by_coll = {str(name): int(cnt) for name, cnt in rows}
        return {"exists": True, "total": sum(by_coll.values()), "by_collection": by_coll}
    finally:
        conn.close()


def _quarantine_episodic_chroma(chroma_sqlite: Path, *, apply: bool) -> dict[str, Any]:
    if not chroma_sqlite.is_file():
        return {"exists": False, "matched": 0, "tagged": 0, "already_tagged": 0}
    conn = sqlite3.connect(str(chroma_sqlite), timeout=10.0)
    try:
        # Match documents directly in Chroma SQLite metadata so we never open a
        # competing ChromaDB PersistentClient lock or delete any vector row.
        docs = conn.execute(
            "SELECT id, string_value FROM embedding_metadata WHERE key = 'chroma:document'"
        ).fetchall()
        matched_ids: list[int] = []
        for emb_id, doc_val in docs:
            if _is_legacy_error_doc(str(doc_val or "")):
                matched_ids.append(int(emb_id))

        already = 0
        to_tag: list[int] = []
        for emb_id in matched_ids:
            existing = conn.execute(
                "SELECT string_value, int_value FROM embedding_metadata WHERE id = ? AND key = 'quarantined'",
                (emb_id,),
            ).fetchone()
            if existing is not None and (
                str(existing[0] or "").lower() == "true" or existing[1] == 1
            ):
                already += 1
            else:
                to_tag.append(emb_id)

        if apply and to_tag:
            for emb_id in to_tag:
                conn.execute(
                    "DELETE FROM embedding_metadata WHERE id = ? AND key = 'quarantined'",
                    (emb_id,),
                )
                conn.execute(
                    "INSERT INTO embedding_metadata (id, key, string_value, int_value, float_value, bool_value) "
                    "VALUES (?, 'quarantined', 'true', NULL, NULL, 1)",
                    (emb_id,),
                )
            conn.commit()
        return {
            "exists": True,
            "matched": len(matched_ids),
            "already_tagged": already,
            "tagged": len(to_tag) if apply else 0,
            "would_tag": len(to_tag),
            "hard_deleted": 0,
        }
    finally:
        conn.close()


def unify(repo_root: Path, *, apply: bool) -> dict[str, Any]:
    report: dict[str, Any] = {"apply": apply, "wal": [], "semantic": {}, "procedural": {}, "archival": {}, "episodic_quarantine": {}}

    # 1. Flip all operational DBs to WAL + busy_timeout=5000.
    for rel in OPERATIONAL_DBS:
        report["wal"].append(_ensure_wal(repo_root / rel, apply=apply))

    bio = BiomimeticMemory(db_path=repo_root / "data/memory/biomimetic.sqlite") if apply else None

    # 2. Import verified semantic.sqlite facts (network="world", trust_ring=0).
    sem_path = repo_root / "data/memory/semantic.sqlite"
    sem_imported = 0
    sem_dedup = 0
    sem_triples = 0
    sem_total = 0
    if sem_path.is_file():
        conn = sqlite3.connect(str(sem_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(facts)").fetchall()}
            where = "WHERE superseded_at IS NULL" if "superseded_at" in cols else ""
            rows = conn.execute(f"SELECT * FROM facts {where}").fetchall()
            sem_total = len(rows)
            for r in rows:
                cat = str(r["category"] or "general").strip()
                key = str(r["key"] or "").strip()
                val = str(r["value"] or "").strip()
                conf = float(r["confidence"] if r["confidence"] is not None else 0.95)
                if not (key and val):
                    continue
                content = f"{key}: {val}"
                chash = _compute_content_hash("world", DEFAULT_WING, cat, key, content)
                if bio is not None:
                    res = bio.retain(
                        content,
                        network="world",
                        entity=cat,
                        slot=key,
                        confidence=conf,
                        importance=0.9,
                        wing=DEFAULT_WING,
                        trust_ring=TRUST_RING_OWNER,
                        source_agent="legacy_semantic_import",
                        bypass_gate=True,
                        content_hash=chash,
                    )
                    if res.get("deduplicated") or res.get("reinforced_existing"):
                        sem_dedup += 1
                    elif res.get("stored"):
                        sem_imported += 1
                    # Also populate clean HGP triple for owner facts.
                    subj = "user" if cat.lower() in {"personal", "user", "identity", "preference"} else cat
                    t_res = bio.add_triple(
                        subj,
                        key.upper(),
                        val,
                        wing=DEFAULT_WING,
                        confidence=conf,
                        source_agent="legacy_semantic_import",
                        trust_ring=TRUST_RING_OWNER,
                    )
                    if t_res.get("ok") and not t_res.get("deduplicated"):
                        sem_triples += 1
        finally:
            conn.close()
    report["semantic"] = {
        "total_active": sem_total,
        "imported": sem_imported,
        "deduplicated": sem_dedup,
        "triples_added": sem_triples,
    }

    # 3. Import procedural.sqlite procedures + reflexions (network="opinion", trust_ring=1).
    proc_path = repo_root / "data/memory/procedural.sqlite"
    proc_imported = 0
    proc_dedup = 0
    ref_imported = 0
    ref_dedup = 0
    if proc_path.is_file():
        conn = sqlite3.connect(str(proc_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            tables = {str(r["name"]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "procedures" in tables:
                for r in conn.execute("SELECT * FROM procedures").fetchall():
                    name = str(r["name"] or "").strip()
                    goal = str(r["trigger_goal"] or "").strip()
                    playbook = str(r["playbook"] or "").strip()
                    if not (name and playbook):
                        continue
                    content = f"[procedure:{name}] goal={goal[:120]} => {playbook[:400]}"
                    chash = _compute_content_hash("opinion", DEFAULT_WING, "procedure", name, content)
                    if bio is not None:
                        res = bio.retain(
                            content,
                            network="opinion",
                            entity="procedure",
                            slot=name[:80],
                            confidence=0.8,
                            importance=0.72,
                            wing=DEFAULT_WING,
                            trust_ring=TRUST_RING_WORKER,
                            source_agent="legacy_procedural_import",
                            bypass_gate=True,
                            content_hash=chash,
                        )
                        if res.get("deduplicated") or res.get("reinforced_existing"):
                            proc_dedup += 1
                        elif res.get("stored"):
                            proc_imported += 1
            if "reflexions" in tables:
                for r in conn.execute("SELECT * FROM reflexions").fetchall():
                    tool = str(r["tool"] or "unknown").strip()
                    rule = str(r["rule"] or "").strip()
                    if not rule:
                        continue
                    content = f"[lesson:{tool}] {rule[:450]}"
                    chash = _compute_content_hash("opinion", DEFAULT_WING, "reflexion", tool, content)
                    if bio is not None:
                        res = bio.retain(
                            content,
                            network="opinion",
                            entity="reflexion",
                            slot=f"{tool}:{int(r['id'] or 0)}"[:80],
                            confidence=0.78,
                            importance=0.70,
                            wing=DEFAULT_WING,
                            trust_ring=TRUST_RING_WORKER,
                            source_agent="legacy_reflexion_import",
                            bypass_gate=True,
                            content_hash=chash,
                        )
                        if res.get("deduplicated") or res.get("reinforced_existing"):
                            ref_dedup += 1
                        elif res.get("stored"):
                            ref_imported += 1
        finally:
            conn.close()
    report["procedural"] = {
        "procedures_imported": proc_imported,
        "procedures_deduplicated": proc_dedup,
        "reflexions_imported": ref_imported,
        "reflexions_deduplicated": ref_dedup,
    }

    # 4. Preserve & report archival_chroma vectors untouched.
    report["archival"] = _count_archival_vectors(repo_root / "data/memory/archival_chroma/chroma.sqlite3")

    # 5. Tag legacy test error entries in episodic_chroma as quarantined=true without deleting.
    report["episodic_quarantine"] = _quarantine_episodic_chroma(
        repo_root / "data/memory/episodic_chroma/chroma.sqlite3",
        apply=apply,
    )

    if bio is not None:
        report["biomimetic_after"] = bio.stats()
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Unify legacy JARVIS memory stores safely (idempotent).")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Inspect without modifying DBs (default).")
    mode.add_argument("--apply", action="store_true", help="Apply idempotent unification and quarantine tags.")
    args = parser.parse_args()
    result = unify(REPO_ROOT, apply=bool(args.apply))
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""
Phase 3 — Memory migration script.

Migrates legacy data sources into the unified MemoryAPI stores:

  data/db/assistant.db              → episodic (SQLite)
  data/conversations/conversations.txt → episodic (SQLite + archival)
  data/conversations/my_personal_chats.json → episodic (SQLite + archival)
  data/training/training_data.jsonl → semantic + archival (dialogs)
  data/training/train-v2.0.json     → semantic (Q&A context)

Safety:
  - Backs up every source file before writing (rollback support).
  - Idempotent: records a manifest; re-running skips already-migrated sources.
  - Dry-run mode: shows what would be migrated without writing.

Usage:
  # Dry run (recommended first)
  python scripts/dev/migrations/migrate_memory.py --dry-run

  # Execute migration
  python scripts/dev/migrations/migrate_memory.py

  # Rollback (restores sources, clears migrated data)
  python scripts/dev/migrations/migrate_memory.py --rollback

Env:
  JARVIS__MEMORY__PERSIST_DIRECTORY   override memory store location
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Allow `python scripts/...` from a source checkout.
ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from jarvis_one.platform.memory_api import MemoryAPI  # noqa: E402
from jarvis_one.platform.paths import DATA_DIR  # noqa: E402
from jarvis_one.core.errors import get_logger  # noqa: E402

logger = get_logger()

MANIFEST_NAME = "migration_manifest.json"
BACKUP_ROOT = ROOT / "artifacts" / "migrations"


# ── helpers ────────────────────────────────────────────────────────────────

def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                # Some .jsonl files are actually a single JSON array pretty-printed
                continue
    return out


# ── source readers ─────────────────────────────────────────────────────────

def read_assistant_db(path: Path) -> list[dict[str, Any]]:
    """Read conversations from the legacy SQLite DB."""
    turns: list[dict[str, Any]] = []
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT id, timestamp, user_input, assistant_response FROM conversations ORDER BY id"
    ).fetchall()
    conn.close()
    for r in rows:
        turns.append(
            {
                "source": "assistant.db",
                "source_id": str(r["id"]),
                "timestamp": r["timestamp"],
                "user": r["user_input"],
                "assistant": r["assistant_response"],
            }
        )
    return turns


def read_conversations_txt(path: Path) -> list[dict[str, Any]]:
    """Parse 'You:' / 'Bot:' alternating lines into turns."""
    turns: list[dict[str, Any]] = []
    lines = [l.rstrip("\n") for l in path.read_text(encoding="utf-8").splitlines()]
    user = None
    user_ts = None
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if line.startswith("You:"):
            user = line[len("You:"):].strip()
        elif line.startswith("Bot:"):
            assistant = line[len("Bot:"):].strip()
            if user is not None:
                turns.append(
                    {
                        "source": "conversations.txt",
                        "source_id": str(uuid.uuid4().hex),
                        "timestamp": now_iso(),
                        "user": user,
                        "assistant": assistant,
                    }
                )
            user = None
    return turns


def read_my_personal_chats(path: Path) -> list[dict[str, Any]]:
    data = load_json(path)
    turns: list[dict[str, Any]] = []
    if isinstance(data, list):
        for item in data:
            turns.append(
                {
                    "source": "my_personal_chats.json",
                    "source_id": str(item.get("id", uuid.uuid4().hex)),
                    "timestamp": item.get("timestamp", now_iso()),
                    "user": item.get("user", ""),
                    "assistant": item.get("assistant", ""),
                }
            )
    return turns


def read_training_jsonl(path: Path) -> list[dict[str, Any]]:
    """training_data.jsonl — JSON array of dialogs (or JSONL lines)."""
    turns: list[dict[str, Any]] = []
    text = path.read_text(encoding="utf-8").strip()
    try:
        data = json.loads(text)
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict) and "dialog" in data:
            items = [data]
        else:
            items = []
    except json.JSONDecodeError:
        # Fall back to line-by-line parsing
        items = load_jsonl(path)
    for obj in items:
        dialog = obj.get("dialog", "")
        if "\n" in dialog:
            parts = dialog.split("\n", 1)
            user = parts[0].replace("User:", "").strip()
            assistant = parts[1].replace("DialoGPT:", "").strip()
        else:
            user, assistant = dialog, ""
        turns.append(
            {
                "source": "training_data.jsonl",
                "source_id": obj.get("id", str(uuid.uuid4().hex)),
                "timestamp": now_iso(),
                "user": user,
                "assistant": assistant,
            }
        )
    return turns


def read_squad_json(path: Path) -> list[dict[str, Any]]:
    """train-v2.0.json — SQuAD style QA pairs → semantic facts."""
    data = load_json(path)
    turns: list[dict[str, Any]] = []
    articles = data.get("data", []) if isinstance(data, dict) else []
    count = 0
    for article in articles:
        title = article.get("title", "")
        for para in article.get("paragraphs", []):
            context = para.get("context", "")
            for qa in para.get("qas", []):
                question = qa.get("question", "")
                answers = qa.get("answers", [])
                answer_text = answers[0].get("text", "") if answers else ""
                turns.append(
                    {
                        "source": "train-v2.0.json",
                        "source_id": qa.get("id", str(uuid.uuid4().hex)),
                        "timestamp": now_iso(),
                        "user": f"Q: {question}",
                        "assistant": f"A: {answer_text}",
                        "metadata": {"context": context[:500], "title": title},
                    }
                )
                count += 1
                if count >= 2000:  # cap: SQuAD is huge; migrate a sample
                    return turns
    return turns


SOURCE_READERS = {
    "assistant.db": read_assistant_db,
    "conversations.txt": read_conversations_txt,
    "my_personal_chats.json": read_my_personal_chats,
    "training_data.jsonl": read_training_jsonl,
    "train-v2.0.json": read_squad_json,
}

SOURCE_PATHS = {
    "assistant.db": DATA_DIR / "db" / "assistant.db",
    "conversations.txt": DATA_DIR / "conversations" / "conversations.txt",
    "my_personal_chats.json": DATA_DIR / "conversations" / "my_personal_chats.json",
    "training_data.jsonl": DATA_DIR / "training" / "training_data.jsonl",
    "train-v2.0.json": DATA_DIR / "training" / "train-v2.0.json",
}


# ── migration ──────────────────────────────────────────────────────────────

class MemoryMigrator:
    def __init__(self, dry_run: bool = False) -> None:
        self.dry_run = dry_run
        self.api = MemoryAPI()
        self.backup_dir: Path | None = None
        self.manifest: dict[str, Any] = {
            "version": 1,
            "created_at": now_iso(),
            "dry_run": dry_run,
            "sources": {},
            "total_turns": 0,
            "status": "pending",
        }

    # ── backup / rollback ──────────────────────────────────────────────

    def _backup_sources(self) -> None:
        if self.dry_run:
            return
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        self.backup_dir = BACKUP_ROOT / f"backup_{ts}"
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        for name, path in SOURCE_PATHS.items():
            if path.exists():
                dest = self.backup_dir / name
                shutil.copy2(path, dest)
                logger.info("Backed up %s → %s", name, dest)

    def _rollback(self) -> None:
        if self.dry_run:
            print("[dry-run] rollback would restore sources and clear migrated data")
            return
        if not self.backup_dir or not self.backup_dir.exists():
            print("No backup found — nothing to roll back.")
            return
        # Restore sources
        for name in SOURCE_PATHS:
            src = self.backup_dir / name
            dst = SOURCE_PATHS[name]
            if src.exists():
                shutil.copy2(src, dst)
                logger.info("Restored %s", name)
        # Clear migrated data (re-create empty stores)
        self.api = MemoryAPI()
        # Remove derived stores so they rebuild empty
        mem_dir = Path(self.api.core.persist_dir).parent
        for sub in ["episodic.sqlite", "episodic_chroma", "semantic.sqlite",
                    "archival_chroma", "knowledge_graph.json", "facts"]:
            p = mem_dir / sub
            if p.exists():
                if p.is_dir():
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    p.unlink(missing_ok=True)
        self.manifest["status"] = "rolled_back"
        self._save_manifest()
        print("Rollback complete.")

    # ── manifest ───────────────────────────────────────────────────────

    def _manifest_path(self) -> Path:
        mem_dir = Path(self.api.core.persist_dir).parent
        return mem_dir / MANIFEST_NAME

    def _save_manifest(self) -> None:
        mp = self._manifest_path()
        mp.write_text(json.dumps(self.manifest, indent=2), encoding="utf-8")

    def _already_migrated(self, name: str) -> bool:
        src = self.manifest["sources"].get(name, {})
        return src.get("migrated") is True and src.get("hash") == sha256_file(SOURCE_PATHS[name])

    # ── run ────────────────────────────────────────────────────────────

    def run(self, sources: list[str] | None = None) -> int:
        sources = sources or list(SOURCE_PATHS.keys())

        # Load existing manifest if present
        mp = self._manifest_path()
        if mp.exists() and not self.dry_run:
            try:
                self.manifest = json.loads(mp.read_text(encoding="utf-8"))
            except Exception:
                pass

        self._backup_sources()

        total = 0
        for name in sources:
            path = SOURCE_PATHS[name]
            if not path.exists():
                logger.warning("Source missing, skipping: %s", path)
                self.manifest["sources"][name] = {
                    "migrated": False,
                    "reason": "missing",
                    "hash": sha256_file(path) if path.exists() else None,
                }
                continue

            if self._already_migrated(name):
                logger.info("Already migrated (hash unchanged): %s", name)
                total += self.manifest["sources"][name].get("turns", 0)
                continue

            logger.info("Reading %s ...", name)
            reader = SOURCE_READERS[name]
            turns = reader(path)
            logger.info("  %d turns read from %s", len(turns), name)

            if self.dry_run:
                print(f"[dry-run] would migrate {len(turns)} turns from {name}")
                self.manifest["sources"][name] = {
                    "migrated": False,
                    "dry_run": True,
                    "turns": len(turns),
                    "hash": sha256_file(path),
                }
                total += len(turns)
                continue

            # Write to MemoryAPI
            written = 0
            for t in turns:
                try:
                    self.api.remember(
                        session_id=f"migrated:{name}",
                        user_input=t["user"],
                        assistant_response=t["assistant"],
                        metadata={
                            "source": t["source"],
                            "source_id": t["source_id"],
                            "original_timestamp": t["timestamp"],
                            **(t.get("metadata") or {}),
                        },
                    )
                    written += 1
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Failed to write turn %s: %s", t.get("source_id"), exc)

            self.manifest["sources"][name] = {
                "migrated": True,
                "turns": written,
                "hash": sha256_file(path),
                "migrated_at": now_iso(),
            }
            total += written
            logger.info("  %d turns written to memory stores", written)

        self.manifest["total_turns"] = total
        self.manifest["status"] = "dry_run" if self.dry_run else "completed"
        self.manifest["completed_at"] = now_iso()
        self._save_manifest()

        print(f"\nMigration {'dry-run' if self.dry_run else ''} complete: {total} turns.")
        if not self.dry_run and self.backup_dir:
            print(f"Backup at: {self.backup_dir}")
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Migrate legacy data into unified memory stores.")
    parser.add_argument("--dry-run", action="store_true", help="Show what would be migrated, do not write.")
    parser.add_argument("--rollback", action="store_true", help="Restore sources and clear migrated data.")
    parser.add_argument("--source", action="append", help="Specific source to migrate (repeatable).")
    args = parser.parse_args()

    migrator = MemoryMigrator(dry_run=args.dry_run)

    if args.rollback:
        migrator._rollback()
        return 0

    return migrator.run(sources=args.source)


if __name__ == "__main__":
    raise SystemExit(main())

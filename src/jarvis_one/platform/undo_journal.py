"""Transactional Undo Journal with rolling shadow snapshots (Phase I).

Records reversible pre-task state in `undo_journal.sqlite` (WAL):
  * File pre-edit snapshots copied to `data/undo_snapshots/` (auto-pruned at 7 days / 200 MB).
  * Git repository commit SHA & dirty diff metadata.
  * Prior clipboard text before `paste` verbs.
  * Per-app active GUI edit count (`Ctrl+Z` rollback hints).

Note: File deletions remain strictly guarded by `[y/N]` + `send2trash` Recycle Bin.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from .paths import DATA_DIR

MAX_AGE_SECONDS = 7 * 86400
MAX_TOTAL_BYTES = 200 * 1024 * 1024  # 200 MB cap


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class UndoJournal:
    """WAL SQLite transactional rollback journal for files, git, clipboard & GUI edits."""

    def __init__(
        self,
        *,
        db_path: Optional[Path] = None,
        snapshot_dir: Optional[Path] = None,
        max_age_seconds: int = MAX_AGE_SECONDS,
        max_total_bytes: int = MAX_TOTAL_BYTES,
    ) -> None:
        self.db_path = Path(db_path) if db_path else (DATA_DIR / "memory" / "undo_journal.sqlite")
        self.snapshot_dir = Path(snapshot_dir) if snapshot_dir else (DATA_DIR / "undo_snapshots")
        self.max_age_seconds = int(max_age_seconds)
        self.max_total_bytes = int(max_total_bytes)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.snapshot_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def close(self) -> None:
        """No-op hook retained for callers using explicit close() or context managers."""
        return None

    def __enter__(self) -> "UndoJournal":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS undo_entries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    kind TEXT NOT NULL,          -- file | git | clipboard | gui_edit
                    target TEXT DEFAULT '',
                    snapshot_path TEXT DEFAULT '',
                    payload_text TEXT DEFAULT '',
                    meta_json TEXT DEFAULT '{}',
                    undone INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL,
                    created_ts REAL NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_undo_run_id ON undo_entries(run_id)")

    def prune(self) -> dict[str, int]:
        """Auto-prune snapshots older than 7 days or exceeding the 200 MB cap."""
        now_ts = time.time()
        removed_files = 0
        files = [p for p in self.snapshot_dir.glob("*") if p.is_file()]
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        total_bytes = 0
        for p in files:
            st = p.stat()
            age = now_ts - st.st_mtime
            if age > self.max_age_seconds or (total_bytes + st.st_size) > self.max_total_bytes:
                try:
                    p.unlink(missing_ok=True)
                    removed_files += 1
                except OSError:
                    pass
            else:
                total_bytes += st.st_size
        return {"removed_files": removed_files, "retained_bytes": total_bytes}

    def snapshot_file(self, run_id: str, file_path: str | Path) -> Optional[dict[str, Any]]:
        """Record byte-exact prior state, including paths that the run will create."""
        src = Path(file_path)
        existed = src.is_file()
        if src.exists() and not existed:
            return None
        snap_path = ""
        if existed:
            snap_name = f"{run_id}_{uuid.uuid4().hex[:8]}_{src.name}"
            snapshot = self.snapshot_dir / snap_name
            shutil.copy2(str(src), str(snapshot))
            snap_path = str(snapshot)
            self.prune()
        now_ts = time.time()
        meta = json.dumps({"existed": existed})
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO undo_entries (run_id, kind, target, snapshot_path, meta_json, created_at, created_ts) VALUES (?, 'file', ?, ?, ?, ?, ?)",
                (str(run_id), str(src.resolve()), snap_path, meta, _now_iso(), now_ts),
            )
            eid = int(cur.lastrowid or 0)
        return {
            "id": eid,
            "run_id": run_id,
            "kind": "file",
            "target": str(src.resolve()),
            "snapshot_path": snap_path,
            "existed": existed,
        }

    def record_clipboard(self, run_id: str, prior_text: str) -> dict[str, Any]:
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO undo_entries (run_id, kind, target, payload_text, created_at, created_ts) VALUES (?, 'clipboard', 'clipboard', ?, ?, ?)",
                (str(run_id), str(prior_text or ""), _now_iso(), time.time()),
            )
            eid = int(cur.lastrowid or 0)
        return {"id": eid, "run_id": run_id, "kind": "clipboard"}

    def record_git_state(self, run_id: str, repo_dir: str | Path, commit_sha: str, dirty_diff: str = "") -> dict[str, Any]:
        meta = {"commit_sha": str(commit_sha or ""), "repo_dir": str(repo_dir)}
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO undo_entries (run_id, kind, target, payload_text, meta_json, created_at, created_ts) VALUES (?, 'git', ?, ?, ?, ?, ?)",
                (str(run_id), str(repo_dir), str(dirty_diff or "")[:100_000], json.dumps(meta), _now_iso(), time.time()),
            )
            eid = int(cur.lastrowid or 0)
        return {"id": eid, "run_id": run_id, "kind": "git", **meta}

    def record_gui_edit(self, run_id: str, app_name: str, edit_count: int = 1) -> dict[str, Any]:
        meta = {"edit_count": max(1, int(edit_count))}
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO undo_entries (run_id, kind, target, meta_json, created_at, created_ts) VALUES (?, 'gui_edit', ?, ?, ?, ?)",
                (str(run_id), str(app_name or ""), json.dumps(meta), _now_iso(), time.time()),
            )
            eid = int(cur.lastrowid or 0)
        return {"id": eid, "run_id": run_id, "kind": "gui_edit", "target": app_name, "edit_count": meta["edit_count"]}

    def undo_run(
        self,
        run_id: str,
        *,
        set_clipboard_fn: Optional[Callable[[str], Any]] = None,
    ) -> dict[str, Any]:
        """Restore files, clipboard & return Ctrl+Z hints for GUI edits in LIFO order."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM undo_entries WHERE run_id = ? AND undone = 0 ORDER BY id DESC",
                (str(run_id),),
            ).fetchall()
        if not rows:
            return {
                "ok": False,
                "run_id": run_id,
                "restored_files": [],
                "clipboard_restored": False,
                "gui_undo_hints": [],
                "git_hints": [],
                "errors": [f"unknown_run_id:{run_id}"],
            }

        restored_files: list[str] = []
        removed_files: list[str] = []
        clipboard_restored = False
        gui_undo_hints: list[dict[str, Any]] = []
        git_hints: list[dict[str, Any]] = []
        errors: list[str] = []
        undone_ids: list[int] = []

        for r in rows:
            eid = int(r["id"])
            kind = str(r["kind"])
            if kind == "file":
                target = Path(str(r["target"]))
                snap = Path(str(r["snapshot_path"]))
                meta = json.loads(str(r["meta_json"] or "{}"))
                if meta.get("existed") is False:
                    try:
                        if target.is_symlink() or target.is_file():
                            target.unlink()
                            removed_files.append(str(target))
                        elif target.exists():
                            errors.append(f"created_file_restore_failed:not_a_file:{target}")
                            continue
                        undone_ids.append(eid)
                    except OSError as exc:
                        errors.append(f"created_file_restore_failed:{target}:{exc}")
                elif snap.is_file():
                    try:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(str(snap), str(target))
                        restored_files.append(str(target))
                        undone_ids.append(eid)
                    except OSError as exc:
                        errors.append(f"file_restore_failed:{target}:{exc}")
                else:
                    errors.append(f"snapshot_missing:{snap}")
            elif kind == "clipboard":
                if set_clipboard_fn is not None:
                    try:
                        set_clipboard_fn(str(r["payload_text"] or ""))
                        clipboard_restored = True
                        undone_ids.append(eid)
                    except Exception as exc:  # noqa: BLE001
                        errors.append(f"clipboard_restore_failed:{exc}")
                else:
                    undone_ids.append(eid)
            elif kind == "gui_edit":
                meta = json.loads(str(r["meta_json"] or "{}"))
                gui_undo_hints.append({"app": str(r["target"]), "ctrl_z_count": int(meta.get("edit_count") or 1)})
                undone_ids.append(eid)
            elif kind == "git":
                meta = json.loads(str(r["meta_json"] or "{}"))
                git_hints.append(meta)
                undone_ids.append(eid)

        if undone_ids:
            with self._connect() as conn:
                conn.executemany("UPDATE undo_entries SET undone = 1 WHERE id = ?", [(i,) for i in undone_ids])

        return {
            "ok": not errors,
            "run_id": run_id,
            "restored_files": restored_files,
            "removed_files": removed_files,
            "clipboard_restored": clipboard_restored,
            "gui_undo_hints": gui_undo_hints,
            "git_hints": git_hints,
            "errors": errors,
        }

    def latest_run_id(self) -> Optional[str]:
        with self._connect() as conn:
            row = conn.execute("SELECT run_id FROM undo_entries WHERE undone = 0 ORDER BY id DESC LIMIT 1").fetchone()
        return str(row["run_id"]) if row is not None else None

    def run_exists(self, run_id: str) -> bool:
        """Return True only when the run has at least one not-yet-undone entry."""
        if not str(run_id or "").strip():
            return False
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM undo_entries WHERE run_id = ? AND undone = 0 LIMIT 1",
                (str(run_id),),
            ).fetchone()
        return row is not None

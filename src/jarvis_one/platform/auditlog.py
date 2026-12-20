"""
Append-only JSONL audit log for security actions.

Every Burp MCP call writes one line with: timestamp, tool, decision, scope
result, redacted arguments, outcome and duration. The file is rotated once it
exceeds a size limit so a long scanning session cannot fill the disk.

The logger is synchronous by design: writes are tiny and ordered, and audit
records must land even if the event loop is shutting down.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .redaction import redact

logger = logging.getLogger("jarvis_one.platform.auditlog")


class SecurityAuditLog:
    def __init__(
        self,
        path: str | Path,
        *,
        max_bytes: int = 5_000_000,
        max_archives: int = 5,
    ) -> None:
        self.path = Path(path)
        self.sqlite_path = self.path.parent / "audit.sqlite"
        self.max_bytes = int(max_bytes)
        self.max_archives = max(0, int(max_archives))
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._prune_archives()
        self._init_sqlite()

    def _connect_sqlite(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.sqlite_path), timeout=10.0)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init_sqlite(self) -> None:
        try:
            conn = self._connect_sqlite()
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    source TEXT NOT NULL,
                    tool TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    detail TEXT,
                    duration_ms INTEGER,
                    record_json TEXT NOT NULL
                )
                """
            )
            conn.commit()
            conn.close()
        except OSError as exc:  # noqa: BLE001
            logger.debug("Could not initialize audit sqlite %s: %s", self.sqlite_path, exc)

    def write(
        self,
        *,
        tool: str,
        decision: str,
        source: str = "unknown",
        arguments: Any = None,
        outcome: str = "ok",
        detail: Optional[str] = None,
        scope: Any = None,
        duration_ms: Optional[int] = None,
        extra: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        record: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "source": source,
            "tool": tool,
            "decision": decision,
            "outcome": outcome,
            "detail": detail,
            "scope": redact(scope),
            "arguments": redact(arguments),
        }
        if duration_ms is not None:
            record["duration_ms"] = int(duration_ms)
        if extra:
            record.update(redact(extra))

        line = json.dumps(record, ensure_ascii=False, sort_keys=True)
        with self._lock:
            try:
                self._rotate_if_needed()
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
                try:
                    conn = self._connect_sqlite()
                    conn.execute(
                        """
                        INSERT INTO audit_events (timestamp, source, tool, decision, outcome, detail, duration_ms, record_json)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            str(record["timestamp"]),
                            str(record["source"]),
                            str(record["tool"]),
                            str(record["decision"]),
                            str(record["outcome"]),
                            record.get("detail"),
                            record.get("duration_ms"),
                            line,
                        ),
                    )
                    conn.commit()
                    conn.close()
                except Exception as sql_exc:  # noqa: BLE001
                    logger.debug("SQLite audit mirror failed %s: %s", self.sqlite_path, sql_exc)
            except OSError as exc:  # noqa: BLE001
                logger.warning("Could not write security audit log %s: %s", self.path, exc)
        return record

    def query_recent(self, limit: int = 50, *, source: Optional[str] = None) -> list[dict[str, Any]]:
        """Query recent audit records from `audit.sqlite`."""
        if not self.sqlite_path.is_file():
            return []
        cap = max(1, min(int(limit or 50), 500))
        try:
            conn = self._connect_sqlite()
            if source:
                rows = conn.execute(
                    "SELECT record_json FROM audit_events WHERE source = ? ORDER BY id DESC LIMIT ?",
                    (str(source), cap),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT record_json FROM audit_events ORDER BY id DESC LIMIT ?",
                    (cap,),
                ).fetchall()
            conn.close()
            out: list[dict[str, Any]] = []
            for row in rows:
                if row and row[0]:
                    out.append(json.loads(row[0]))
            return out
        except Exception:  # noqa: BLE001
            return []

    def _rotate_if_needed(self) -> None:
        try:
            if self.path.exists() and self.path.stat().st_size >= self.max_bytes:
                stamp = int(time.time())
                archive = self.path.with_name(f"{self.path.stem}.{stamp}{self.path.suffix}")
                counter = 1
                while archive.exists():
                    archive = self.path.with_name(f"{self.path.stem}.{stamp}.{counter}{self.path.suffix}")
                    counter += 1
                os.replace(self.path, archive)
                self._prune_archives()
        except OSError as exc:  # noqa: BLE001
            logger.warning("Could not rotate audit log %s: %s", self.path, exc)

    def _prune_archives(self) -> None:
        """Keep only the newest `max_archives` rotated files (bounded disk use)."""
        try:
            archives = sorted(
                self.path.parent.glob(f"{self.path.stem}.*{self.path.suffix}"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for stale in archives[self.max_archives:]:
                try:
                    stale.unlink()
                except OSError:
                    pass
        except OSError as exc:  # noqa: BLE001
            logger.warning("Could not prune audit archives in %s: %s", self.path.parent, exc)

    def tail(self, limit: int = 50) -> list[dict[str, Any]]:
        """Return the last `limit` audit records (best effort)."""
        limit = max(1, min(int(limit), 1000))
        if not self.path.exists():
            return []
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                lines = handle.readlines()[-limit:]
        except OSError:
            return []
        records: list[dict[str, Any]] = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return records

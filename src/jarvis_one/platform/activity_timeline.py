"""Opt-in Privacy-Filtered Local Activity Timeline (`data/activity_timeline.sqlite`, WAL + FTS5).

Records foreground window title, executable name, optional browser URL, and filtered
snippet text every ~15-30 s on window change. Enforces a strict privacy denylist
(password managers, incognito/private windows, banking domains, `.env`/secret filenames,
lock screen) and auto-prunes raw text older than 14 days.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from .ambient_context import _foreground_window
from .paths import DATA_DIR

logger = logging.getLogger("jarvis_one.platform.activity_timeline")

PRIVACY_DENY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:1password|bitwarden|keepass|lastpass|dashlane|keeper|proton\s*pass|authenticator)\b", re.I),
    re.compile(r"\b(?:incognito|inprivate|private\s+browsing|tor\s+browser)\b", re.I),
    re.compile(r"\b(?:lockapp|logonui|windows\s+lock\s+screen|credential\s+manager|uac)\b", re.I),
    re.compile(r"\b(?:bank|banking|chase|hdfc|icici|sbi|axis|paypal|stripe\s+dashboard|coinbase|binance|metamask)\b", re.I),
    re.compile(r"(?:\.env\b|id_rsa|credentials\.json|secrets\.ya?ml|wallet\.dat|\.pem\b|\.pfx\b)", re.I),
)


def is_sensitive_activity(title: str = "", process: str = "", url: str = "") -> tuple[bool, str]:
    """Return `(True, reason)` when window/process/URL matches the privacy denylist."""
    combined = f"{process} | {title} | {url}"
    for pat in PRIVACY_DENY_PATTERNS:
        m = pat.search(combined)
        if m:
            return True, f"privacy_denylist:{m.group(0).lower()}"
    return False, ""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class ActivityTimeline:
    """SQLite WAL + FTS5 local activity timeline with strict privacy denylist & 14-day retention."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        *,
        enabled: bool = True,
        interval_seconds: float = 20.0,
        retention_days: int = 14,
    ) -> None:
        self.db_path = Path(db_path) if db_path else (DATA_DIR / "activity_timeline.sqlite")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.enabled = bool(enabled)
        self.interval_seconds = max(5.0, float(interval_seconds or 20.0))
        self.retention_days = max(1, int(retention_days or 14))
        self._lock = threading.Lock()
        self._last_sig: str = ""
        self._stop_event: Optional[asyncio.Event] = None
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    process TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL DEFAULT '',
                    url TEXT NOT NULL DEFAULT '',
                    snippet TEXT NOT NULL DEFAULT '',
                    raw_pruned INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_activity_ts ON events(ts);
                CREATE VIRTUAL TABLE IF NOT EXISTS events_fts USING fts5(
                    process, title, url, snippet, content='events', content_rowid='id'
                );
                """
            )

    def record_event(
        self,
        *,
        process: str = "",
        title: str = "",
        url: str = "",
        snippet: str = "",
        ts: Optional[str] = None,
        dedupe: bool = True,
    ) -> dict[str, Any]:
        """Record one activity event if enabled and NOT matched by the privacy denylist."""
        if not self.enabled:
            return {"ok": True, "recorded": False, "reason": "disabled"}
        proc = str(process or "").strip()[:120]
        ttl = str(title or "").strip()[:240]
        u = str(url or "").strip()[:400]
        snip = str(snippet or "").strip()[:800]
        if not (proc or ttl):
            return {"ok": True, "recorded": False, "reason": "empty"}

        blocked, reason = is_sensitive_activity(title=ttl, process=proc, url=u)
        if blocked:
            return {"ok": True, "recorded": False, "blocked": True, "reason": reason}

        sig = f"{proc.lower()}|{ttl.lower()}|{u.lower()}"
        stamp = ts or _now_iso()
        with self._lock:
            if dedupe and sig == self._last_sig:
                return {"ok": True, "recorded": False, "reason": "unchanged_window"}
            self._last_sig = sig
            with self._connect() as conn:
                cur = conn.execute(
                    "INSERT INTO events (ts, process, title, url, snippet, raw_pruned) VALUES (?, ?, ?, ?, ?, 0)",
                    (stamp, proc, ttl, u, snip),
                )
                rowid = int(cur.lastrowid or 0)
                conn.execute(
                    "INSERT INTO events_fts (rowid, process, title, url, snippet) VALUES (?, ?, ?, ?, ?)",
                    (rowid, proc, ttl, u, snip),
                )
        return {"ok": True, "recorded": True, "id": rowid, "ts": stamp}

    def capture_once(self) -> dict[str, Any]:
        """Sample foreground window on Windows with zero GPU cost."""
        if not self.enabled:
            return {"ok": True, "recorded": False, "reason": "disabled"}
        win = _foreground_window()
        if not win.get("available"):
            return {"ok": False, "recorded": False, "reason": "foreground_window_unavailable"}
        return self.record_event(process=str(win.get("process") or ""), title=str(win.get("title") or ""))

    def search(self, query: str, *, limit: int = 15) -> list[dict[str, Any]]:
        """Full-text search across recorded non-sensitive timeline events."""
        q = str(query or "").strip()
        cap = max(1, min(int(limit or 15), 100))
        with self._connect() as conn:
            if not q:
                rows = conn.execute(
                    "SELECT id, ts, process, title, url, snippet FROM events ORDER BY id DESC LIMIT ?",
                    (cap,),
                ).fetchall()
            else:
                safe_q = re.sub(r"[^a-zA-Z0-9_]+", " ", q).strip()
                if not safe_q:
                    return []
                fts_q = " OR ".join(f'"{tok}"*' for tok in safe_q.split()[:8])
                rows = conn.execute(
                    """
                    SELECT e.id, e.ts, e.process, e.title, e.url, e.snippet
                    FROM events_fts f
                    JOIN events e ON e.id = f.rowid
                    WHERE events_fts MATCH ?
                    ORDER BY e.id DESC
                    LIMIT ?
                    """,
                    (fts_q, cap),
                ).fetchall()
        return [dict(r) for r in rows]

    def prune_old(self, *, days: Optional[int] = None, now: Optional[datetime] = None) -> dict[str, Any]:
        """Auto-prune raw snippet text older than `retention_days` (default 14 days)."""
        keep_days = max(1, int(days if days is not None else self.retention_days))
        cutoff = ((now or datetime.now(timezone.utc)) - timedelta(days=keep_days)).isoformat()
        with self._lock, self._connect() as conn:
            old_rows = conn.execute(
                "SELECT id, process, title, url, snippet FROM events WHERE ts < ? AND raw_pruned = 0",
                (cutoff,),
            ).fetchall()
            pruned = 0
            for r in old_rows:
                conn.execute("UPDATE events SET snippet = '', raw_pruned = 1 WHERE id = ?", (int(r["id"]),))
                conn.execute(
                    "INSERT INTO events_fts(events_fts, rowid, process, title, url, snippet) VALUES ('delete', ?, ?, ?, ?, ?)",
                    (int(r["id"]), r["process"], r["title"], r["url"], r["snippet"]),
                )
                conn.execute(
                    "INSERT INTO events_fts (rowid, process, title, url, snippet) VALUES (?, ?, ?, ?, '')",
                    (int(r["id"]), r["process"], r["title"], r["url"]),
                )
                pruned += 1
        return {"ok": True, "pruned": pruned, "cutoff": cutoff, "retention_days": keep_days}

    def set_enabled(self, enabled: bool) -> dict[str, Any]:
        self.enabled = bool(enabled)
        return {"ok": True, "enabled": self.enabled}

    def stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            total = int(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0])
            pruned = int(conn.execute("SELECT COUNT(*) FROM events WHERE raw_pruned = 1").fetchone()[0])
        return {
            "ok": True,
            "enabled": self.enabled,
            "db_path": str(self.db_path),
            "events_total": total,
            "raw_pruned": pruned,
            "retention_days": self.retention_days,
            "interval_seconds": self.interval_seconds,
        }

    async def run_loop(self) -> None:
        self._stop_event = asyncio.Event()
        while not self._stop_event.is_set():
            try:
                if self.enabled:
                    await asyncio.to_thread(self.capture_once)
            except Exception as exc:  # noqa: BLE001
                logger.debug("activity timeline sample failed: %s", exc)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.interval_seconds)
            except asyncio.TimeoutError:
                continue

    def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()

"""Living Ambient Windows Observer, VibeLifeBench Policy, and Lifelong User Model (JARVIS v3.0).

Implements:
  1. 0-LLM Lightweight Windows 11 Ambient Observer (arXiv:2611.13457):
     samples foreground window, Git branch, CPU/RAM/disk every 30s into a
     rolling ring buffer with 0 LLM calls.
  2. VibeLifeBench Act / Ask / Stay-Silent Policy (arXiv:2608.10875):
     defaults to silent; surfaces HUD alerts only on concrete threshold
     crossings with cooldowns.
  3. Structured Lifelong User Model (data/memory/user_model.sqlite, WAL):
     stable_trait | recurring_event | ephemeral_constraint (with TTL) | episode.
  4. ACE Structured Delta Merges for USER.md (<= 1,375) and MEMORY.md (<= 2,200).
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import sqlite3
import subprocess
import time
import uuid
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterator, Optional

import psutil

from .paths import CONFIG_DIR, DATA_DIR, REPO_ROOT
from .universal_tools import scan_memory_write

logger = logging.getLogger(__name__)

VALID_USER_KINDS = frozenset({"stable_trait", "recurring_event", "ephemeral_constraint", "episode"})


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _foreground_window_title() -> str:
    if os.name != "nt":
        return ""
    try:
        import ctypes

        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        # PrivacyBlinder check: never record sensitive window titles
        low = title.lower()
        if any(s in low for s in ("keepass", "bitwarden", "1password", "incognito", "inprivate", ".env")):
            return "[REDACTED_SENSITIVE_WINDOW]"
        return title[:120]
    except Exception:
        return ""


def _current_git_branch(repo_root: Path) -> str:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        return proc.stdout.strip() if proc.returncode == 0 else ""
    except Exception:
        return ""


class AmbientObserver:
    """0-LLM lightweight Windows 11 ambient context observer."""

    def __init__(
        self,
        *,
        interval_s: float = 30.0,
        cooldown_s: float = 300.0,
        ram_alert_pct: float = 92.0,
        disk_min_gb: float = 3.0,
        repo_root: Optional[Path] = None,
        notify_cb: Optional[Callable[[dict[str, Any]], Awaitable[None]]] = None,
    ) -> None:
        self.interval_s = max(5.0, float(interval_s))
        self.cooldown_s = max(10.0, float(cooldown_s))
        self.ram_alert_pct = float(ram_alert_pct)
        self.disk_min_gb = float(disk_min_gb)
        self.repo_root = Path(repo_root) if repo_root else REPO_ROOT
        self.notify_cb = notify_cb
        self.ring: deque[dict[str, Any]] = deque(maxlen=20)
        self._last_alert_ts: Optional[float] = None
        self._running = False
        self._task: Optional[asyncio.Task[None]] = None
        self.llm_calls = 0

    def sample_once(self) -> dict[str, Any]:
        """Collect one lightweight snapshot with 0 LLM calls."""
        ram_pct = float(psutil.virtual_memory().percent)
        cpu_pct = float(psutil.cpu_percent(interval=None))
        free_gb = round(shutil.disk_usage(self.repo_root).free / (1024**3), 2)
        snap = {
            "ts": _now_utc().isoformat(),
            "foreground": _foreground_window_title(),
            "git_branch": _current_git_branch(self.repo_root),
            "cpu_pct": cpu_pct,
            "ram_pct": ram_pct,
            "disk_free_gb": free_gb,
        }
        self.ring.append(snap)
        return snap

    def evaluate_policy(self, snap: dict[str, Any], *, now_ts: Optional[float] = None) -> dict[str, Any]:
        """VibeLifeBench Act / Ask / Stay-Silent policy (defaults to silent)."""
        ts = now_ts if now_ts is not None else time.monotonic()
        ram = float(snap.get("ram_pct") or 0.0)
        disk = float(snap.get("disk_free_gb") or 999.0)
        reasons: list[str] = []
        if ram >= self.ram_alert_pct:
            reasons.append(f"RAM high ({ram:.1f}% >= {self.ram_alert_pct:.0f}%)")
        if disk < self.disk_min_gb:
            reasons.append(f"Disk low ({disk:.2f}GB < {self.disk_min_gb:.1f}GB)")

        if not reasons:
            return {"decision": "silent", "reason": "nominal"}
        if self._last_alert_ts is not None and (ts - self._last_alert_ts) < self.cooldown_s:
            return {"decision": "silent", "reason": "cooldown_active", "suppressed": reasons}
        self._last_alert_ts = ts
        return {"decision": "ask", "reason": "; ".join(reasons), "snapshot": snap}

    def summary_line(self) -> str:
        snap = self.ring[-1] if self.ring else self.sample_once()
        fg = snap.get("foreground") or "desktop"
        br = snap.get("git_branch") or "-"
        return f"[AMBIENT] fg={fg!r} | branch={br} | ram={snap['ram_pct']:.1f}% | disk={snap['disk_free_gb']}GB"

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        try:
            self._task = asyncio.get_running_loop().create_task(self._loop())
        except RuntimeError:
            self._running = False

    async def _loop(self) -> None:
        while self._running:
            try:
                snap = self.sample_once()
                pol = self.evaluate_policy(snap)
                if pol["decision"] in {"act", "ask"} and self.notify_cb is not None:
                    await self.notify_cb(pol)
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                logger.debug("AmbientObserver tick error: %s", exc)
            await asyncio.sleep(self.interval_s)

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None


class LifelongUserModel:
    """WAL SQLite structured user model with expiry TTLs and supersession."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path) if db_path else (DATA_DIR / "memory" / "user_model.sqlite")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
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

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS user_facts (
                    fact_id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    fact_key TEXT NOT NULL,
                    value TEXT NOT NULL,
                    why TEXT NOT NULL DEFAULT '',
                    source_run_id TEXT NOT NULL DEFAULT '',
                    expires_at TEXT DEFAULT NULL,
                    superseded_by TEXT DEFAULT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_uf_kind_key ON user_facts(kind, fact_key)")

    def upsert(
        self,
        *,
        kind: str,
        key: str,
        value: str,
        why: str = "",
        source_run_id: str = "",
        ttl_seconds: Optional[int] = None,
    ) -> dict[str, Any]:
        if kind not in VALID_USER_KINDS:
            return {"ok": False, "error": f"invalid kind {kind!r}; expected one of {sorted(VALID_USER_KINDS)}"}
        safe, reason = scan_memory_write(f"{key}: {value}")
        if not safe:
            return {"ok": False, "blocked": True, "error": reason}

        fid = f"uf-{uuid.uuid4().hex[:10]}"
        now = _now_utc()
        exp = (now + timedelta(seconds=int(ttl_seconds))).isoformat() if ttl_seconds is not None else None
        with self._connect() as conn:
            conn.execute(
                "UPDATE user_facts SET superseded_by = ? WHERE kind = ? AND fact_key = ? AND superseded_by IS NULL",
                (fid, kind, key),
            )
            conn.execute(
                """
                INSERT INTO user_facts (fact_id, kind, fact_key, value, why, source_run_id, expires_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (fid, kind, key, value, why, source_run_id, exp, now.isoformat()),
            )
        return {"ok": True, "fact_id": fid, "kind": kind, "key": key, "expires_at": exp}

    def recall_active(self, *, kind: Optional[str] = None, now: Optional[datetime] = None) -> list[dict[str, Any]]:
        ref_iso = (now or _now_utc()).isoformat()
        with self._connect() as conn:
            if kind:
                rows = conn.execute(
                    """
                    SELECT * FROM user_facts
                    WHERE kind = ? AND superseded_by IS NULL AND (expires_at IS NULL OR expires_at > ?)
                    ORDER BY created_at DESC
                    """,
                    (kind, ref_iso),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM user_facts
                    WHERE superseded_by IS NULL AND (expires_at IS NULL OR expires_at > ?)
                    ORDER BY created_at DESC
                    """,
                    (ref_iso,),
                ).fetchall()
            return [dict(r) for r in rows]


def ace_delta_merge(
    target_path: Path,
    deltas: list[dict[str, str]],
    *,
    max_chars: int = 2200,
) -> dict[str, Any]:
    """ACE structured delta merge for USER.md (<= 1,375) and MEMORY.md (<= 2,200).

    Each delta is `{"op": "upsert"|"deprecate", "id": "<bullet_id>", "text": "<fact>"}`.
    Preserves existing non-conflicting bullets and enforces scan_memory_write().
    """
    existing_lines = (
        [ln.rstrip() for ln in target_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        if target_path.is_file()
        else []
    )
    if not existing_lines:
        existing_lines = [f"# {target_path.stem} (Frozen)"]

    header = existing_lines[0] if existing_lines[0].startswith("#") else f"# {target_path.stem}"
    body = existing_lines[1:] if existing_lines[0].startswith("#") else existing_lines

    applied = 0
    for d in deltas:
        op = str(d.get("op") or "upsert").lower()
        bid = str(d.get("id") or "").strip()
        txt = str(d.get("text") or "").strip()
        if op == "upsert":
            safe, reason = scan_memory_write(txt)
            if not safe:
                return {"ok": False, "blocked": True, "error": reason}
        tag = f"[{bid}] " if bid else ""
        # Remove any prior line with the same [bid]
        if bid:
            body = [ln for ln in body if f"[{bid}]" not in ln]
        if op == "upsert" and txt:
            new_line = f"- {tag}{txt}"
            if new_line not in body:
                body.append(new_line)
            applied += 1
        elif op == "deprecate" and bid:
            applied += 1

    out_lines = [header] + body
    rendered = "\n".join(out_lines) + "\n"
    while len(rendered) > max_chars and len(body) > 1:
        body.pop(0)
        rendered = "\n".join([header] + body) + "\n"
    if len(rendered) > max_chars:
        rendered = rendered[: max_chars - 1] + "\n"

    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(rendered, encoding="utf-8")
    return {"ok": True, "applied": applied, "chars": len(rendered), "path": str(target_path)}

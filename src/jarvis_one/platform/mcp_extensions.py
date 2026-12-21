"""MCP 2026-07-28 extensions: Durable Async Tasks & Verified Skills (L4-09).

- ``TaskRegistry`` (``io.modelcontextprotocol/tasks``): SQLite WAL-backed task
  handles with states ``working``, ``input_required``, ``completed``, ``failed``,
  ``cancelled``, TTL expiry, ``pollIntervalMs``, and strict client-ownership
  binding (client A cannot read, update, or cancel client B's task ID).
- ``SkillCatalog`` (``io.modelcontextprotocol/skills``): serves ``SKILL.md``
  packs with SHA-256 manifest verification and XPIA admission scanning
  (tampered or injection-flagged skills are rejected cleanly).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Mapping, Optional

from .injection_guard import scan_skill_for_admission


class MCPTaskState(str, Enum):
    WORKING = "working"
    INPUT_REQUIRED = "input_required"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


_TERMINAL = frozenset({MCPTaskState.COMPLETED, MCPTaskState.FAILED, MCPTaskState.CANCELLED})


@dataclass(frozen=True)
class MCPTask:
    task_id: str
    client_id: str
    tool_name: str
    state: MCPTaskState
    result_json: str
    prompt_for_input: str
    error: str
    ttl_ms: int
    poll_interval_ms: int
    expires_at: float
    created_at: float
    updated_at: float

    @property
    def result(self) -> Any:
        try:
            return json.loads(self.result_json) if self.result_json else None
        except json.JSONDecodeError:
            return None

    def to_protocol_dict(self) -> dict[str, Any]:
        return {
            "resultType": "task",
            "taskId": self.task_id,
            "tool": self.tool_name,
            "status": self.state.value,
            "ttlMs": self.ttl_ms,
            "pollIntervalMs": self.poll_interval_ms,
            "inputRequired": self.prompt_for_input if self.state is MCPTaskState.INPUT_REQUIRED else "",
            "result": self.result if self.state is MCPTaskState.COMPLETED else None,
            "error": self.error if self.state is MCPTaskState.FAILED else "",
            "expiresAt": self.expires_at,
            "updatedAt": self.updated_at,
        }


class MCPTaskRegistry:
    """SQLite WAL durable task store with strict per-client isolation."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._is_memory = str(db_path) == ":memory:"
        self.db_path = ":memory:" if self._is_memory else str(Path(db_path))
        if not self._is_memory:
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        with self._lock:
            if not self._is_memory:
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS mcp_tasks (
                    task_id TEXT PRIMARY KEY,
                    client_id TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    state TEXT NOT NULL,
                    result_json TEXT NOT NULL DEFAULT '',
                    prompt_for_input TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT '',
                    ttl_ms INTEGER NOT NULL,
                    poll_interval_ms INTEGER NOT NULL,
                    expires_at REAL NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            self._conn.commit()

    @staticmethod
    def _row(r: sqlite3.Row) -> MCPTask:
        return MCPTask(
            task_id=r["task_id"],
            client_id=r["client_id"],
            tool_name=r["tool_name"],
            state=MCPTaskState(r["state"]),
            result_json=r["result_json"],
            prompt_for_input=r["prompt_for_input"],
            error=r["error"],
            ttl_ms=int(r["ttl_ms"]),
            poll_interval_ms=int(r["poll_interval_ms"]),
            expires_at=float(r["expires_at"]),
            created_at=float(r["created_at"]),
            updated_at=float(r["updated_at"]),
        )

    def create(
        self,
        *,
        client_id: str,
        tool_name: str,
        ttl_ms: int = 300_000,
        poll_interval_ms: int = 1000,
        now: Optional[float] = None,
    ) -> MCPTask:
        ts = time.time() if now is None else float(now)
        ttl = max(1_000, int(ttl_ms))
        tid = f"task-{uuid.uuid4().hex[:16]}"
        expires = ts + (ttl / 1000.0)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO mcp_tasks (
                    task_id, client_id, tool_name, state, result_json,
                    prompt_for_input, error, ttl_ms, poll_interval_ms,
                    expires_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, '', '', '', ?, ?, ?, ?, ?)
                """,
                (tid, str(client_id), str(tool_name), MCPTaskState.WORKING.value, ttl, max(200, int(poll_interval_ms)), expires, ts, ts),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM mcp_tasks WHERE task_id = ?", (tid,)).fetchone()
            return self._row(row)

    def get(self, task_id: str, *, client_id: str, now: Optional[float] = None) -> Optional[MCPTask]:
        """Return task only when owned by ``client_id`` and not expired."""
        ts = time.time() if now is None else float(now)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM mcp_tasks WHERE task_id = ? AND client_id = ?",
                (str(task_id), str(client_id)),
            ).fetchone()
            if row is None:
                return None
            task = self._row(row)
            if task.state not in _TERMINAL and ts >= task.expires_at:
                self._conn.execute(
                    "UPDATE mcp_tasks SET state = ?, error = 'task_expired', updated_at = ? WHERE task_id = ?",
                    (MCPTaskState.FAILED.value, ts, task.task_id),
                )
                self._conn.commit()
                updated = self._conn.execute("SELECT * FROM mcp_tasks WHERE task_id = ?", (task.task_id,)).fetchone()
                return self._row(updated)
            return task

    def request_input(self, task_id: str, *, client_id: str, prompt: str, now: Optional[float] = None) -> Optional[MCPTask]:
        return self._transition(task_id, client_id=client_id, new_state=MCPTaskState.INPUT_REQUIRED, prompt=prompt, now=now)

    def complete(self, task_id: str, *, client_id: str, result: Any, now: Optional[float] = None) -> Optional[MCPTask]:
        return self._transition(task_id, client_id=client_id, new_state=MCPTaskState.COMPLETED, result=result, now=now)

    def fail(self, task_id: str, *, client_id: str, error: str, now: Optional[float] = None) -> Optional[MCPTask]:
        return self._transition(task_id, client_id=client_id, new_state=MCPTaskState.FAILED, error=error, now=now)

    def cancel(self, task_id: str, *, client_id: str, now: Optional[float] = None) -> Optional[MCPTask]:
        return self._transition(task_id, client_id=client_id, new_state=MCPTaskState.CANCELLED, error="cancelled_by_client", now=now)

    def _transition(
        self,
        task_id: str,
        *,
        client_id: str,
        new_state: MCPTaskState,
        result: Any = None,
        prompt: str = "",
        error: str = "",
        now: Optional[float] = None,
    ) -> Optional[MCPTask]:
        ts = time.time() if now is None else float(now)
        with self._lock:
            existing = self.get(task_id, client_id=client_id, now=ts)
            if existing is None or existing.state in _TERMINAL:
                return existing
            res_json = json.dumps(result, default=str) if new_state is MCPTaskState.COMPLETED else existing.result_json
            self._conn.execute(
                """
                UPDATE mcp_tasks
                SET state = ?, result_json = ?, prompt_for_input = ?, error = ?, updated_at = ?
                WHERE task_id = ? AND client_id = ?
                """,
                (new_state.value, res_json, str(prompt), str(error), ts, task_id, str(client_id)),
            )
            self._conn.commit()
            return self.get(task_id, client_id=client_id, now=ts)


# ── Verified Skills Extension (io.modelcontextprotocol/skills) ───────────────


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class SkillCatalog:
    """Serves verified ``SKILL.md`` packs with SHA-256 manifest checks & XPIA screening."""

    def __init__(self, roots: Sequence[Path] | tuple[Path, ...] = (), *, pinned_digests: Optional[Mapping[str, str]] = None) -> None:
        self.roots = tuple(Path(r) for r in roots)
        self.pinned_digests = dict(pinned_digests or {})

    def list_skills(self) -> list[dict[str, Any]]:
        """Return safe metadata catalog for skills that pass XPIA & optional digest pinning."""
        items: list[dict[str, Any]] = []
        for root in self.roots:
            if not root.is_dir():
                continue
            for md in sorted(root.rglob("SKILL.md")):
                skill_id = md.parent.name
                try:
                    raw = md.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                digest = _sha256_text(raw)
                ok_scan, report = scan_skill_for_admission(raw, origin=f"skill:{skill_id}")
                pinned = self.pinned_digests.get(skill_id)
                digest_ok = (pinned is None) or (pinned == digest)
                if not ok_scan or not digest_ok:
                    continue
                items.append(
                    {
                        "id": skill_id,
                        "sha256": digest,
                        "bytes": len(raw.encode("utf-8")),
                        "verified": True,
                        "risk_score": round(report.risk_score, 3),
                    }
                )
        return items

    def get_skill(self, skill_id: str, *, expected_sha256: str = "") -> dict[str, Any]:
        """Return full ``SKILL.md`` only if it exists, passes XPIA scan, and matches expected SHA-256."""
        clean_id = str(skill_id or "").strip()
        if not clean_id or "/" in clean_id or "\\" in clean_id or ".." in clean_id:
            return {"ok": False, "error": "invalid_skill_id"}
        for root in self.roots:
            candidate = root / clean_id / "SKILL.md"
            if not candidate.is_file():
                continue
            raw = candidate.read_text(encoding="utf-8", errors="replace")
            digest = _sha256_text(raw)
            pinned = self.pinned_digests.get(clean_id)
            if pinned is not None and pinned != digest:
                return {"ok": False, "error": "manifest_digest_mismatch", "id": clean_id}
            if expected_sha256 and expected_sha256 != digest:
                return {"ok": False, "error": "expected_digest_mismatch", "id": clean_id}
            ok_scan, report = scan_skill_for_admission(raw, origin=f"skill:{clean_id}")
            if not ok_scan:
                return {"ok": False, "error": "skill_failed_xpia_scan", "id": clean_id, "findings": [f.to_dict() for f in report.findings]}
            return {"ok": True, "id": clean_id, "sha256": digest, "content": raw, "verified": True}
        return {"ok": False, "error": "skill_not_found", "id": clean_id}

"""SQLite execution audit ledger, checkpoint persistence, and run undo helpers."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional

from ..dynamic.contracts import CONTRACT_VERSION, migrate_legacy_run_dict
from ..paths import DATA_DIR
from ..system_ops import undo_run_edits
from .models import WorklistRun, WorklistStep

logger = logging.getLogger("jarvis_one.platform.orchestrator")


def init_sqlite_db(self) -> None:
    if self._sqlite_path is None:
        return
    try:
        self._sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self._sqlite_path), timeout=10.0)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS worklist_runs (
                run_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                goal TEXT NOT NULL,
                status TEXT NOT NULL,
                payload TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS execution_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                step_id INTEGER NOT NULL,
                tool TEXT NOT NULL,
                status TEXT NOT NULL,
                duration_ms REAL DEFAULT 0.0,
                error TEXT DEFAULT '',
                created_at TEXT NOT NULL
            )
            """
        )
        conn.commit()
        conn.close()
    except Exception as exc:  # noqa: BLE001
        logger.debug("worklist sqlite init failed: %s", exc)

def record_execution_audit(self, run: WorklistRun, step: WorklistStep) -> None:
    critic = getattr(self, "critic", None)
    if critic is not None and hasattr(critic, "log_atif_trace"):
        try:
            exit_code: Optional[int] = None
            obs = ""
            if isinstance(step.result, Mapping):
                rc = step.result.get("returncode", step.result.get("exit_code"))
                if rc is not None:
                    try:
                        exit_code = int(rc)
                    except (TypeError, ValueError):
                        exit_code = None
                obs = str(
                    step.result.get("error")
                    or step.result.get("stdout")
                    or step.result.get("message")
                    or step.result.get("status")
                    or ""
                )[:360]
            elif step.result is not None:
                obs = str(step.result)[:360]
            if step.error and not obs:
                obs = str(step.error)[:360]
            verifier_res = "pass" if step.status == "done" else ("fail" if step.status == "failed" else str(step.status))
            critic.log_atif_trace(
                run_id=run.run_id,
                step_id=int(step.id),
                observation=obs,
                tool=step.tool,
                arguments=dict(step.arguments or {}),
                latency_ms=float(step.duration_ms or 0.0),
                exit_code=exit_code,
                verifier_result=verifier_res,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("ATIF trace insert failed: %s", exc)
    if self._sqlite_path is None:
        return
    try:
        conn = sqlite3.connect(str(self._sqlite_path), timeout=10.0)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute(
            """
            INSERT INTO execution_audit (run_id, step_id, tool, status, duration_ms, error, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run.run_id,
                int(step.id),
                step.tool,
                step.status,
                float(step.duration_ms or 0.0),
                str(step.error or "")[:400],
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        conn.commit()
        conn.close()
    except Exception as exc:  # noqa: BLE001
        logger.debug("execution audit insert failed: %s", exc)

def list_execution_audit(self, limit: int = 50) -> list[dict[str, Any]]:
    if self._sqlite_path is None or not self._sqlite_path.is_file():
        return []
    try:
        conn = sqlite3.connect(str(self._sqlite_path), timeout=10.0)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT run_id, step_id, tool, status, duration_ms, error, created_at FROM execution_audit ORDER BY id DESC LIMIT ?",
            (max(1, min(int(limit or 50), 500)),),
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]
    except Exception:  # noqa: BLE001
        return []

def checkpoint_path(self, run_id: str) -> Optional[Path]:
    if self.memory is None and self.checkpoint_dir == (DATA_DIR / "worklists"):
        return None
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(run_id or ""))
    if not safe_id:
        return None
    return self.checkpoint_dir / f"{safe_id}.json"

def write_checkpoint(self, run: WorklistRun) -> None:
    path = self._checkpoint_path(run.run_id)
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = run.to_dict()
        # Keep checkpoints compact by capping huge step results (e.g. raw image b64)
        compact_steps = []
        for st in data.get("steps") or []:
            st_copy = dict(st)
            if st_copy.get("result") is not None:
                raw_res = st_copy["result"]
                if isinstance(raw_res, dict) and "image_b64" in raw_res:
                    raw_res = {k: (f"<b64:{len(str(v))}>" if k == "image_b64" else v) for k, v in raw_res.items()}
                st_copy["result"] = raw_res
            compact_steps.append(st_copy)
        data["steps"] = compact_steps
        data["max_steps_limit"] = run.max_steps_limit
        data["max_replans"] = run.max_replans
        data["_replans_used"] = run._replans_used
        data["auto_approve_caution"] = run.auto_approve_caution
        data["approved_dangerous"] = run.approved_dangerous
        data["forbid_dangerous"] = run.forbid_dangerous
        data["blackboard"] = run.blackboard
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, default=str), encoding="utf-8")
        tmp.replace(path)
        self._prune_checkpoints(path.parent)
        if self._sqlite_path is not None:
            try:
                conn = sqlite3.connect(str(self._sqlite_path), timeout=10.0)
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA busy_timeout=5000")
                conn.execute(
                    """
                    INSERT INTO worklist_runs (run_id, session_id, goal, status, payload, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(run_id) DO UPDATE SET
                        status=excluded.status,
                        payload=excluded.payload,
                        updated_at=excluded.updated_at
                    """,
                    (
                        run.run_id,
                        run.session_id,
                        run.goal,
                        run.status,
                        json.dumps(data, ensure_ascii=False, default=str),
                        datetime.now(timezone.utc).isoformat(),
                    ),
                )
                conn.commit()
                conn.close()
            except Exception as sql_exc:  # noqa: BLE001
                logger.debug("sqlite checkpoint write failed: %s", sql_exc)
    except Exception as exc:  # noqa: BLE001
        logger.debug("worklist checkpoint write failed: %s", exc)

def prune_checkpoints(directory: Path, *, max_runs: int) -> None:
    try:
        files = sorted(
            directory.glob("*.json"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for stale in files[max_runs:]:
            try:
                stale.unlink()
            except OSError:
                pass
    except OSError:
        pass

def load_checkpoint(self, run_id: str, *, default_max_steps: int) -> Optional[WorklistRun]:
    data: Any = None
    path = self._checkpoint_path(run_id)
    if path is not None and path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            data = None
    if data is None and self._sqlite_path is not None and self._sqlite_path.is_file():
        try:
            conn = sqlite3.connect(str(self._sqlite_path), timeout=10.0)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")
            row = conn.execute("SELECT payload FROM worklist_runs WHERE run_id = ?", (run_id,)).fetchone()
            conn.close()
            if row and row[0]:
                data = json.loads(row[0])
        except Exception:  # noqa: BLE001
            data = None
    if not isinstance(data, Mapping):
        return None
    data = migrate_legacy_run_dict(data)
    steps = [
        WorklistStep(
            id=int(s.get("id") or idx),
            title=str(s.get("title") or s.get("tool") or ""),
            tool=str(s.get("tool") or ""),
            arguments=dict(s.get("arguments") or {}),
            safety=str(s.get("safety") or "safe"),
            status=str(s.get("status") or "pending"),
            result=s.get("result"),
            error=s.get("error"),
            duration_ms=float(s.get("duration_ms") or 0.0),
            repair_attempted=bool(s.get("repair_attempted")),
            diagnosis_id=int(s.get("diagnosis_id") or 0),
        )
        for idx, s in enumerate(data.get("steps") or [], start=1)
        if isinstance(s, Mapping)
    ]
    bb = data.get("blackboard") if isinstance(data.get("blackboard"), Mapping) else {}
    return WorklistRun(
        run_id=str(data.get("run_id") or run_id),
        session_id=str(data.get("session_id") or "default"),
        goal=str(data.get("goal") or ""),
        intent=str(data.get("intent") or "action"),
        goal_summary=str(data.get("goal_summary") or ""),
        status=str(data.get("status") or "planned"),
        pause_requested=bool(data.get("pause_requested", False)),
        steps=steps,
        final_answer=str(data.get("final_answer") or ""),
        pending_step_id=data.get("pending_step_id"),
        backend_used=data.get("backend"),
        model_used=data.get("model"),
        available=bool(data.get("available", True)),
        degraded_reason=data.get("degraded_reason"),
        errors=list(data.get("errors") or []),
        sent_at=str(data.get("sent_at") or ""),
        replied_at=str(data.get("replied_at") or ""),
        auto_approve_caution=bool(data.get("auto_approve_caution", False)),
        approved_dangerous=bool(data.get("approved_dangerous", False)),
        forbid_dangerous=bool(data.get("forbid_dangerous", False)),
        max_steps_limit=int(data.get("max_steps_limit") or default_max_steps),
        max_replans=int(data.get("max_replans") or 12),
        _replans_used=int(data.get("_replans_used") or 0),
        blackboard={
            "artifacts": list(bb.get("artifacts") or []),
            "notes": list(bb.get("notes") or []),
            "agents_used": list(bb.get("agents_used") or []),
            "found_files": list(bb.get("found_files") or []),
            "failed_approaches": list(bb.get("failed_approaches") or []),
            "milestone_digest": list(bb.get("milestone_digest") or []),
        },
        contract_version=int(data.get("contract_version") or CONTRACT_VERSION),
        run_context=dict(data.get("run_context") or {}),
        goals=[dict(g) for g in (data.get("goals") or []) if isinstance(g, Mapping)],
        observations=[dict(o) for o in (data.get("observations") or []) if isinstance(o, Mapping)],
        outcomes=[dict(o) for o in (data.get("outcomes") or []) if isinstance(o, Mapping)],
        public_events=[dict(e) for e in (data.get("public_events") or []) if isinstance(e, Mapping)],
        deliveries=[dict(d) for d in (data.get("deliveries") or []) if isinstance(d, Mapping)],
        intent_shadow=dict(data.get("intent_shadow") or {}) if isinstance(data.get("intent_shadow"), Mapping) else {},
    )

def clear_runs(self, session_id: Optional[str] = None) -> int:
    """Clear in-memory and disk-checkpointed worklist runs (all or for one session)."""
    removed = 0
    for rid, run in list(self._runs.items()):
        if session_id is None or run.session_id == session_id:
            self._runs.pop(rid, None)
            removed += 1
    cp_dir = self.checkpoint_dir
    if cp_dir is not None and cp_dir.is_dir():
        for path in cp_dir.glob("*.json"):
            if session_id is None:
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    pass
            else:
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(data, Mapping) and data.get("session_id") == session_id:
                        path.unlink()
                        removed += 1
                except Exception:  # noqa: BLE001
                    pass
    return removed

def undo_run(self, run_id: str) -> dict[str, Any]:
    """Restore pre-edit snapshots captured for `run_id`."""
    return undo_run_edits(run_id, undo_dir=self.checkpoint_dir / "undo")

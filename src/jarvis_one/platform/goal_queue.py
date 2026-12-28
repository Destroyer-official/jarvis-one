"""Durable SQLite-Backed Background Goal Queue (Wave 2)."""
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .paths import DATA_DIR

logger = logging.getLogger("jarvis_one.platform.goal_queue")


class DurableGoalQueue:
    """Reboot-safe background Goal Queue (Decompose -> Execute -> Observe -> Replan -> Escalate)."""

    def __init__(self, *, db_path: Optional[Path] = None, max_attempts: int = 3) -> None:
        self.db_path = Path(db_path) if db_path else (DATA_DIR / "memory" / "goal_queue.sqlite")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.max_attempts = max(1, int(max_attempts))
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
                CREATE TABLE IF NOT EXISTS goal_queue (
                    goal_id TEXT PRIMARY KEY,
                    goal TEXT NOT NULL,
                    session_id TEXT NOT NULL DEFAULT 'hud:owner',
                    priority INTEGER NOT NULL DEFAULT 5,
                    status TEXT NOT NULL DEFAULT 'queued',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 3,
                    progress_note TEXT NOT NULL DEFAULT '',
                    result_json TEXT NOT NULL DEFAULT '{}',
                    error TEXT NOT NULL DEFAULT '',
                    run_id TEXT NOT NULL DEFAULT '',
                    notify_channel TEXT NOT NULL DEFAULT '',
                    notify_target TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_gq_status_prio ON goal_queue(status, priority DESC, created_at ASC);
                """
            )
            # Upgrade existing databases in place without losing queued goals
            cols = {r[1] for r in conn.execute("PRAGMA table_info(goal_queue)").fetchall()}
            if "notify_channel" not in cols:
                conn.execute("ALTER TABLE goal_queue ADD COLUMN notify_channel TEXT NOT NULL DEFAULT ''")
            if "notify_target" not in cols:
                conn.execute("ALTER TABLE goal_queue ADD COLUMN notify_target TEXT NOT NULL DEFAULT ''")
            # Recover any goals left 'running' across a crash/reboot back to 'queued'
            conn.execute(
                "UPDATE goal_queue SET status = 'queued', updated_at = ? WHERE status = 'running'",
                (datetime.now(timezone.utc).isoformat(),),
            )

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        try:
            result = json.loads(row["result_json"] or "{}")
        except Exception:
            result = {}
        return {
            "goal_id": row["goal_id"],
            "goal": row["goal"],
            "session_id": row["session_id"],
            "priority": row["priority"],
            "status": row["status"],
            "attempts": row["attempts"],
            "max_attempts": row["max_attempts"],
            "progress_note": row["progress_note"],
            "result": result,
            "error": row["error"],
            "run_id": row["run_id"],
            "notify_channel": row["notify_channel"] if "notify_channel" in row.keys() else "",
            "notify_target": row["notify_target"] if "notify_target" in row.keys() else "",
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def enqueue(
        self,
        goal: str,
        *,
        session_id: str = "hud:owner",
        priority: int = 5,
        max_attempts: Optional[int] = None,
        notify_channel: str = "",
        notify_target: str = "",
    ) -> dict[str, Any]:
        clean_goal = str(goal or "").strip()
        if not clean_goal:
            raise ValueError("goal must not be empty")
        gid = uuid.uuid4().hex[:12]
        now = datetime.now(timezone.utc).isoformat()
        eff_attempts = max(1, int(max_attempts or self.max_attempts))
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO goal_queue
                    (goal_id, goal, session_id, priority, status, attempts, max_attempts, notify_channel, notify_target, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'queued', 0, ?, ?, ?, ?, ?)
                """,
                (
                    gid,
                    clean_goal,
                    str(session_id or "hud:owner"),
                    int(priority),
                    eff_attempts,
                    str(notify_channel or "").strip().lower(),
                    str(notify_target or "").strip(),
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM goal_queue WHERE goal_id = ?", (gid,)).fetchone()
        return self._row_to_dict(row)

    def claim_next(self) -> Optional[dict[str, Any]]:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM goal_queue WHERE status = 'queued' ORDER BY priority DESC, created_at ASC LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE goal_queue SET status = 'running', attempts = attempts + 1, updated_at = ? WHERE goal_id = ? AND status = 'queued'",
                (now, row["goal_id"]),
            )
            updated = conn.execute("SELECT * FROM goal_queue WHERE goal_id = ?", (row["goal_id"],)).fetchone()
        return self._row_to_dict(updated) if updated else None

    def update_progress(self, goal_id: str, note: str, *, run_id: str = "") -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                "UPDATE goal_queue SET progress_note = ?, run_id = CASE WHEN ? != '' THEN ? ELSE run_id END, updated_at = ? WHERE goal_id = ?",
                (str(note or "")[:500], run_id, run_id, now, goal_id),
            )

    def complete(self, goal_id: str, result: dict[str, Any], *, run_id: str = "") -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                "UPDATE goal_queue SET status = 'completed', result_json = ?, error = '', run_id = CASE WHEN ? != '' THEN ? ELSE run_id END, updated_at = ? WHERE goal_id = ?",
                (json.dumps(result or {}, default=str), run_id, run_id, now, goal_id),
            )

    def fail(self, goal_id: str, error: str, *, retry: bool = True) -> str:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            row = conn.execute("SELECT attempts, max_attempts FROM goal_queue WHERE goal_id = ?", (goal_id,)).fetchone()
            if row is None:
                return "missing"
            can_retry = retry and int(row["attempts"]) < int(row["max_attempts"])
            new_status = "queued" if can_retry else "escalated"
            conn.execute(
                "UPDATE goal_queue SET status = ?, error = ?, updated_at = ? WHERE goal_id = ?",
                (new_status, str(error or "")[:800], now, goal_id),
            )
            return new_status

    def cancel(self, goal_id: str) -> Optional[dict[str, Any]]:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                "UPDATE goal_queue SET status = 'cancelled', updated_at = ? WHERE goal_id = ? AND status IN ('queued', 'running')",
                (now, goal_id),
            )
            row = conn.execute("SELECT * FROM goal_queue WHERE goal_id = ?", (goal_id,)).fetchone()
        return self._row_to_dict(row) if row else None

    def get(self, goal_id: str) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM goal_queue WHERE goal_id = ?", (goal_id,)).fetchone()
        return self._row_to_dict(row) if row else None

    def list_goals(self, *, status: Optional[str] = None, limit: int = 50) -> list[dict[str, Any]]:
        cap = max(1, min(int(limit or 50), 200))
        with self._connect() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM goal_queue WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                    (status, cap),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM goal_queue ORDER BY created_at DESC LIMIT ?",
                    (cap,),
                ).fetchall()
        return [self._row_to_dict(r) for r in rows]


class GoalQueueWorker:
    """Async background worker that executes DurableGoalQueue items via WorklistOrchestrator."""

    def __init__(
        self,
        queue: DurableGoalQueue,
        *,
        orchestrator: Any = None,
        unified_agent: Any = None,
        events: Any = None,
        poll_seconds: float = 3.0,
        notify_fn: Optional[Callable[[dict[str, Any]], Any]] = None,
        notify_channel: str = "",
        notify_target: str = "",
        whatsapp_bridge_url: str = "http://127.0.0.1:18082",
        whatsapp_notifier: Optional[Callable[..., Any]] = None,
    ) -> None:
        self.queue = queue
        self.orchestrator = orchestrator
        self.unified_agent = unified_agent
        self.events = events
        self.poll_seconds = max(0.2, float(poll_seconds))
        self.notify_fn = notify_fn
        self.notify_channel = str(notify_channel or "").strip().lower()
        self.notify_target = str(notify_target or "").strip()
        self.whatsapp_bridge_url = str(whatsapp_bridge_url or "http://127.0.0.1:18082").strip()
        self.whatsapp_notifier = whatsapp_notifier
        self._running = False
        self._task: Optional[asyncio.Task[None]] = None

    async def _dispatch_notifications(self, updated: dict[str, Any]) -> None:
        if self.events is not None and hasattr(self.events, "publish"):
            try:
                await self.events.publish(f"goal.{updated['status']}", updated)
            except Exception as exc:  # noqa: BLE001
                logger.debug("GoalQueueWorker event publish failed: %s", exc)
        if callable(self.notify_fn):
            try:
                res = self.notify_fn(updated)
                if asyncio.iscoroutine(res):
                    await res
            except Exception as exc:  # noqa: BLE001
                logger.debug("GoalQueueWorker notify_fn failed: %s", exc)

        # Channel push-back fires only on terminal states so retries don't spam the user.
        if updated.get("status") not in ("completed", "escalated", "failed", "cancelled"):
            return
        channel = str(updated.get("notify_channel") or self.notify_channel or "").strip().lower()
        target = str(updated.get("notify_target") or self.notify_target or "").strip()
        if channel == "whatsapp" and target:
            try:
                notifier = self.whatsapp_notifier
                if notifier is None:
                    from .async_delegation import notify_whatsapp_completion  # noqa: PLC0415

                    notifier = notify_whatsapp_completion
                if asyncio.iscoroutinefunction(notifier):
                    await notifier(
                        updated,
                        bridge_url=self.whatsapp_bridge_url,
                        recipient=target,
                    )
                else:
                    res = await asyncio.to_thread(
                        notifier,
                        updated,
                        bridge_url=self.whatsapp_bridge_url,
                        recipient=target,
                    )
                    if asyncio.iscoroutine(res):
                        await res
            except Exception as exc:  # noqa: BLE001
                logger.debug("GoalQueueWorker whatsapp push-back failed: %s", exc)

    async def process_one(self) -> Optional[dict[str, Any]]:
        item = self.queue.claim_next()
        if item is None:
            return None
        gid = item["goal_id"]
        if self.unified_agent is None and self.orchestrator is None:
            self.queue.fail(gid, "orchestrator unavailable", retry=False)
            updated = self.queue.get(gid)
            if updated:
                await self._dispatch_notifications(updated)
            return updated
        try:
            if self.unified_agent is not None and not str(item["goal"]).strip().startswith("/"):
                self.queue.update_progress(gid, "Executing via UnifiedAgent")
                uni_res = await self.unified_agent.run(
                    item["goal"],
                    session_id=item["session_id"],
                )
                run_id = str(getattr(uni_res, "run_id", "") or "")
                if not getattr(uni_res, "available", True):
                    self.queue.fail(gid, str(getattr(uni_res, "degraded_reason", "run failed") or "run failed"), retry=True)
                else:
                    self.queue.complete(gid, {
                        "run_id": run_id,
                        "status": "completed",
                        "final_answer": str(getattr(uni_res, "response", "") or "")[:1500],
                    }, run_id=run_id)
            else:
                self.queue.update_progress(gid, "Executing via WorklistOrchestrator")
                run = await self.orchestrator.run(
                    item["goal"],
                    session_id=item["session_id"],
                    auto_approve_caution=True,
                )
                payload = run.to_dict() if hasattr(run, "to_dict") else {"final_answer": str(run)}
                run_id = str(payload.get("run_id") or "")
                if payload.get("status") == "failed":
                    errs = "; ".join(str(e) for e in (payload.get("errors") or [])) or "run failed"
                    self.queue.fail(gid, errs, retry=True)
                else:
                    self.queue.complete(gid, {
                        "run_id": run_id,
                        "status": payload.get("status"),
                        "final_answer": str(payload.get("final_answer") or "")[:1500],
                    }, run_id=run_id)
        except Exception as exc:  # noqa: BLE001
            self.queue.fail(gid, f"{type(exc).__name__}: {exc}", retry=True)

        updated = self.queue.get(gid)
        if updated:
            await self._dispatch_notifications(updated)
        return updated

    async def _loop(self) -> None:
        while self._running:
            try:
                processed = await self.process_one()
                if processed is not None:
                    continue
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                logger.debug("GoalQueueWorker error: %s", exc)
            await asyncio.sleep(self.poll_seconds)

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        try:
            self._task = asyncio.get_running_loop().create_task(self._loop())
        except RuntimeError:
            self._running = False

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

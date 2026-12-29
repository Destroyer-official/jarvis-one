"""Autonomous Cron, Webhook & Event Engine (KAIROS + PeakShift + Isolated Sessions).

Combines:
  - WAL SQLite persistence (data/memory/cron_jobs.sqlite) synced with configs/CRONS.yaml
  - 5-field cron schedule matcher (local IST / Asia/Kolkata)
  - Authenticated local HTTP webhook triggers (POST /api/crons/trigger/{job_id})
  - OS / Flow anomaly event triggers
  - Isolated sessions (cron:<job_id>:<run_id>) so background runs never pollute HUD/WhatsApp
  - 0-LLM Flow check first, escalating to UnifiedAgent only when needed under a 15-45s budget
  - PeakShift foreground-priority lock (defers LLM cron runs while interactive chat is active)
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterator, Optional
from zoneinfo import ZoneInfo

import yaml

from .flows import FlowRunner
from .paths import CONFIG_DIR, DATA_DIR

logger = logging.getLogger(__name__)

IST_TZ = ZoneInfo("Asia/Kolkata")


class PeakShiftLock:
    """Tracks active interactive HUD/WhatsApp turns so background crons defer cleanly."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active = 0

    def enter(self) -> None:
        with self._lock:
            self._active += 1

    def exit(self) -> None:
        with self._lock:
            self._active = max(0, self._active - 1)

    def is_foreground_active(self) -> bool:
        with self._lock:
            return self._active > 0


def _match_cron_field(expr: str, value: int, min_v: int, max_v: int) -> bool:
    for part in str(expr or "*").split(","):
        part = part.strip()
        if not part:
            continue
        if part == "*":
            return True
        if part.startswith("*/"):
            try:
                step = int(part[2:])
                if step > 0 and (value - min_v) % step == 0:
                    return True
            except ValueError:
                continue
        elif "-" in part:
            try:
                a, b = part.split("-", 1)
                if int(a) <= value <= int(b):
                    return True
            except ValueError:
                continue
        else:
            try:
                if int(part) == value:
                    return True
            except ValueError:
                continue
    return False


def cron_matches(schedule: str, dt: Optional[datetime] = None) -> bool:
    """Evaluate a standard 5-field cron expression against IST (Asia/Kolkata) time."""
    fields = str(schedule or "").split()
    if len(fields) != 5:
        return False
    now = dt.astimezone(IST_TZ) if dt is not None else datetime.now(IST_TZ)
    # Convert Python weekday (Mon=0..Sun=6) to cron weekday (Sun=0..Sat=6)
    cron_wd = (now.weekday() + 1) % 7
    return (
        _match_cron_field(fields[0], now.minute, 0, 59)
        and _match_cron_field(fields[1], now.hour, 0, 23)
        and _match_cron_field(fields[2], now.day, 1, 31)
        and _match_cron_field(fields[3], now.month, 1, 12)
        and _match_cron_field(fields[4], cron_wd, 0, 6)
    )


def curate_memory_md(
    memory: Any,
    *,
    memory_md_path: Optional[Path] = None,
    max_chars: int = 2200,
) -> dict[str, Any]:
    """Letta/Hermes idle MEMORY.md auto-curation with write-path security scan."""
    from .universal_tools import scan_memory_write

    path = Path(memory_md_path) if memory_md_path else (CONFIG_DIR / "MEMORY.md")
    existing = path.read_text(encoding="utf-8") if path.is_file() else "# Long-Term Frozen Memory (<= 2,200 chars)\n"
    lines = [ln.rstrip() for ln in existing.splitlines() if ln.strip()]
    seen = {ln.lower() for ln in lines}

    added = 0
    if memory is not None and hasattr(memory, "recent_turns"):
        try:
            turns = memory.recent_turns("default", limit=15) or []
            for t in turns:
                txt = str(t.get("user_input") or "").strip()
                if len(txt) < 12 or len(txt) > 140:
                    continue
                if not any(k in txt.lower() for k in ("prefer", "always", "my ", "i use", "remember")):
                    continue
                safe, _ = scan_memory_write(txt)
                if not safe:
                    continue
                bullet = f"- {txt}"
                if bullet.lower() not in seen:
                    lines.append(bullet)
                    seen.add(bullet.lower())
                    added += 1
        except Exception:  # noqa: BLE001
            pass

    content = "\n".join(lines) + "\n"
    if len(content) > max_chars:
        content = content[: max_chars - 1] + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return {"ok": True, "added": added, "chars": len(content), "path": str(path)}


class CronEngine:
    """Persistent, PeakShift-aware autonomous cron & trigger scheduler."""

    def __init__(
        self,
        *,
        db_path: Optional[Path] = None,
        yaml_path: Optional[Path] = None,
        flow_runner: Optional[FlowRunner] = None,
        unified_agent: Any = None,
        peak_shift: Optional[PeakShiftLock] = None,
        evolution_loop: Any = None,
        notify_cb: Optional[Callable[[dict[str, Any]], Awaitable[None]]] = None,
    ) -> None:
        self.db_path = Path(db_path) if db_path else (DATA_DIR / "memory" / "cron_jobs.sqlite")
        self.yaml_path = Path(yaml_path) if yaml_path else (CONFIG_DIR / "CRONS.yaml")
        self.flow_runner = flow_runner or FlowRunner()
        self.unified_agent = unified_agent
        self.peak_shift = peak_shift or PeakShiftLock()
        self.evolution_loop = evolution_loop
        self.notify_cb = notify_cb
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()
        self._sync_from_yaml()
        self._running = False
        self._task: Optional[asyncio.Task[None]] = None
        self._last_tick_minute: Optional[str] = None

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
                CREATE TABLE IF NOT EXISTS cron_jobs (
                    job_id TEXT PRIMARY KEY,
                    schedule TEXT NOT NULL,
                    prompt TEXT NOT NULL DEFAULT '',
                    flow TEXT NOT NULL DEFAULT '',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    budget_s INTEGER NOT NULL DEFAULT 20,
                    notify_json TEXT NOT NULL DEFAULT '["hud"]',
                    failures INTEGER NOT NULL DEFAULT 0,
                    last_run_at TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS cron_runs (
                    run_id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    trigger_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    summary TEXT NOT NULL DEFAULT '',
                    duration_ms REAL NOT NULL DEFAULT 0.0,
                    llm_calls INTEGER NOT NULL DEFAULT 0,
                    deferred INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                )
                """
            )

    def _sync_from_yaml(self) -> None:
        if not self.yaml_path.is_file():
            return
        try:
            data = yaml.safe_load(self.yaml_path.read_text(encoding="utf-8")) or {}
        except Exception as exc:  # noqa: BLE001
            logger.debug("CRONS.yaml parse skipped: %s", exc)
            return
        jobs = data.get("jobs") if isinstance(data, dict) else []
        if not isinstance(jobs, list):
            return
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            for item in jobs:
                if not isinstance(item, dict) or not item.get("id"):
                    continue
                jid = str(item["id"]).strip()
                existing = conn.execute("SELECT job_id FROM cron_jobs WHERE job_id = ?", (jid,)).fetchone()
                if existing is None:
                    conn.execute(
                        """
                        INSERT INTO cron_jobs (job_id, schedule, prompt, flow, enabled, budget_s, notify_json, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            jid,
                            str(item.get("schedule") or "*/15 * * * *"),
                            str(item.get("prompt") or ""),
                            str(item.get("flow") or ""),
                            1 if item.get("enabled", True) else 0,
                            int(item.get("budget_s") or 20),
                            json.dumps(item.get("notify") or ["hud"]),
                            now,
                        ),
                    )

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM cron_jobs ORDER BY job_id ASC").fetchall()
            return [
                {
                    "job_id": r["job_id"],
                    "schedule": r["schedule"],
                    "prompt": r["prompt"],
                    "flow": r["flow"],
                    "enabled": bool(r["enabled"]),
                    "budget_s": int(r["budget_s"]),
                    "notify": json.loads(r["notify_json"] or '["hud"]'),
                    "failures": int(r["failures"]),
                    "last_run_at": r["last_run_at"],
                }
                for r in rows
            ]

    def get_job(self, job_id: str) -> Optional[dict[str, Any]]:
        for j in self.list_jobs():
            if j["job_id"] == job_id:
                return j
        return None

    def add_job(
        self,
        *,
        job_id: str,
        schedule: str,
        prompt: str = "",
        flow: str = "",
        notify: Optional[list[str]] = None,
        enabled: bool = True,
        budget_s: int = 20,
    ) -> dict[str, Any]:
        jid = str(job_id or "").strip()
        if not jid:
            return {"ok": False, "error": "job_id must not be empty"}
        if len(str(schedule or "").split()) != 5:
            return {"ok": False, "error": "schedule must be a 5-field cron expression"}
        eff_budget = max(15, min(45, int(budget_s or 20)))
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO cron_jobs (job_id, schedule, prompt, flow, enabled, budget_s, notify_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    schedule=excluded.schedule,
                    prompt=excluded.prompt,
                    flow=excluded.flow,
                    enabled=excluded.enabled,
                    budget_s=excluded.budget_s,
                    notify_json=excluded.notify_json,
                    updated_at=excluded.updated_at
                """,
                (jid, schedule, prompt, flow, 1 if enabled else 0, eff_budget, json.dumps(notify or ["hud"]), now),
            )
        return {"ok": True, "job": self.get_job(jid)}

    def toggle_job(self, job_id: str, *, enabled: bool) -> dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE cron_jobs SET enabled = ?, updated_at = ? WHERE job_id = ?",
                (1 if enabled else 0, now, job_id),
            )
            if cur.rowcount == 0:
                return {"ok": False, "error": f"cron job not found: {job_id}"}
        return {"ok": True, "job": self.get_job(job_id)}

    def delete_job(self, job_id: str) -> dict[str, Any]:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM cron_jobs WHERE job_id = ?", (job_id,))
            if cur.rowcount == 0:
                return {"ok": False, "error": f"cron job not found: {job_id}"}
        return {"ok": True, "deleted": job_id}

    def list_runs(self, job_id: Optional[str] = None, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if job_id:
                rows = conn.execute(
                    "SELECT * FROM cron_runs WHERE job_id = ? ORDER BY created_at DESC LIMIT ?",
                    (job_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM cron_runs ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]

    async def trigger_job(
        self,
        job_id: str,
        *,
        trigger_type: str = "webhook",
        respect_peak_shift: bool = True,
    ) -> dict[str, Any]:
        job = self.get_job(job_id)
        if job is None:
            return {"ok": False, "error": f"cron job not found: {job_id}"}

        t0 = time.perf_counter()
        run_id = f"cr-{uuid.uuid4().hex[:8]}"
        session_id = f"cron:{job_id}:{run_id}"
        now = datetime.now(timezone.utc).isoformat()
        llm_calls = 0
        deferred = False
        status = "completed"
        summary = ""

        # 1. Deterministic 0-LLM Flow first (or native nightly_evolution consolidation)
        flow_name = str(job.get("flow") or "").strip()
        need_llm = False
        if job_id == "nightly_evolution" or flow_name == "nightly_evolution":
            evo = self.evolution_loop
            if evo is None:
                from .evolution_loop import EvolutionLoop  # noqa: PLC0415

                evo = EvolutionLoop(peak_shift=self.peak_shift)
                self.evolution_loop = evo
            evo_res = await asyncio.to_thread(evo.run_consolidation, respect_peak_shift=respect_peak_shift)
            if evo_res.get("deferred"):
                status = "deferred_peakshift"
                deferred = True
                summary = str(evo_res.get("summary") or "Deferred by PeakShift (foreground chat active)")
            else:
                status = "completed" if evo_res.get("ok", True) else "error"
                summary = (
                    f"runs={evo_res.get('runs_scanned', 0)}, "
                    f"lessons=+{evo_res.get('lessons_added', 0)}, "
                    f"skills={len(evo_res.get('skills_crystallized') or [])}, "
                    f"rejected={evo_res.get('rejected', 0)}"
                )
        elif flow_name == "memory_curate":
            mem = getattr(getattr(self.unified_agent, "tools", None), "memory", None)
            c_res = curate_memory_md(mem)
            summary = f"[memory_curate] added={c_res['added']} chars={c_res['chars']}"
        elif flow_name:
            f_res = await self.flow_runner.run_flow(flow_name, escalate=False)
            summary = f"[{flow_name}] {f_res.detail}"
            need_llm = bool(f_res.anomaly and job.get("prompt"))
        elif job.get("prompt"):
            need_llm = True

        # 2. PeakShift check before any LLM escalation
        if need_llm and respect_peak_shift and self.peak_shift.is_foreground_active():
            status = "deferred_peakshift"
            deferred = True
            summary = (summary + " | " if summary else "") + "Deferred by PeakShift (foreground chat active)"
        elif need_llm and self.unified_agent is not None:
            budget = max(15.0, min(45.0, float(job.get("budget_s") or 20)))
            try:
                uni_res = await asyncio.wait_for(
                    self.unified_agent.run(
                        f"{job['prompt']}\nContext: {summary}" if summary else job["prompt"],
                        session_id=session_id,
                    ),
                    timeout=budget,
                )
                llm_calls = 1
                summary = str(getattr(uni_res, "response", "") or summary)[:600]
                if not getattr(uni_res, "available", True):
                    status = "error"
            except asyncio.TimeoutError:
                status = "timeout"
                summary = f"Cron job exceeded {budget}s KAIROS budget"
            except Exception as exc:  # noqa: BLE001
                status = "error"
                summary = f"Cron escalation error: {exc}"

        duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO cron_runs (run_id, job_id, session_id, trigger_type, status, summary, duration_ms, llm_calls, deferred, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (run_id, job_id, session_id, trigger_type, status, summary, duration_ms, llm_calls, 1 if deferred else 0, now),
            )
            conn.execute(
                "UPDATE cron_jobs SET last_run_at = ?, failures = CASE WHEN ? IN ('error', 'timeout') THEN failures + 1 ELSE 0 END WHERE job_id = ?",
                (now, status, job_id),
            )

        record = {
            "ok": status in {"completed", "deferred_peakshift"},
            "run_id": run_id,
            "job_id": job_id,
            "session_id": session_id,
            "trigger_type": trigger_type,
            "status": status,
            "summary": summary,
            "duration_ms": duration_ms,
            "llm_calls": llm_calls,
            "deferred": deferred,
            "notify": job.get("notify") or ["hud"],
        }
        if self.notify_cb is not None:
            try:
                await self.notify_cb(record)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Cron notify_cb failed: %s", exc)
        return record

    async def tick_once(self, dt: Optional[datetime] = None) -> list[dict[str, Any]]:
        now_ist = dt.astimezone(IST_TZ) if dt is not None else datetime.now(IST_TZ)
        minute_key = now_ist.strftime("%Y-%m-%d %H:%M")
        if self._last_tick_minute == minute_key:
            return []
        self._last_tick_minute = minute_key
        results = []
        for job in self.list_jobs():
            if not job["enabled"]:
                continue
            if cron_matches(job["schedule"], now_ist):
                results.append(await self.trigger_job(job["job_id"], trigger_type="cron"))
        return results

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
                await self.tick_once()
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                logger.debug("CronEngine tick failed: %s", exc)
            await asyncio.sleep(20.0)

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

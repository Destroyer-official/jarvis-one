"""Scheduled jobs plugin: interval / daily / one-shot execution of safe tools.

Jobs are persisted as JSON, validated on create, and executed by an
in-process asyncio loop started in `setup()` (cancelled in `teardown()`).
A job may only target a non-`dangerous` tool: a stored approval must never
become a standing licence to run shell/power/launch actions unattended.
Creation and `run_now` both require the plugin enabled and `approved=true`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import yaml

from jarvis_one.platform.auditlog import SecurityAuditLog
from jarvis_one.platform.paths import REPO_ROOT
from jarvis_one.platform.plugin import JarvisPlugin, PluginContext, ToolSpec
from jarvis_one.platform.redaction import redact

logger = logging.getLogger("jarvis_one.plugins.system_scheduler")

DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "require_approval": True,
    "file": "data/schedules.json",
    "audit_log": "data/logs/scheduler_audit.jsonl",
    "poll_seconds": 5,
    "max_jobs": 50,
}

_NAME_RE = re.compile(r"^[A-Za-z0-9 _-]{1,64}$")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
MIN_INTERVAL_SECONDS = 60
MAX_INTERVAL_SECONDS = 86_400


def _resolve(value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else REPO_ROOT / path


def _load_plugins_file(settings: dict[str, Any]) -> dict[str, Any]:
    path = _resolve("configs/plugins.yaml")
    try:
        payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not read %s: %s", path, exc)
        return {}
    entry = (payload.get("plugins") or {}).get("system_scheduler") if isinstance(payload, dict) else None
    return dict(entry) if isinstance(entry, dict) else {}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_dt(value: str) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed.astimezone(timezone.utc)


def compute_next_run(schedule: dict[str, Any], *, after: datetime, last_run_at: Optional[str] = None) -> Optional[str]:
    """Next ISO run time strictly after `after`, or None when exhausted."""
    kind = schedule.get("kind")
    if kind == "interval":
        seconds = int(schedule.get("seconds") or 0)
        anchor = _parse_dt(last_run_at) if last_run_at else None
        base = anchor or after
        return (base + timedelta(seconds=seconds)).isoformat()
    if kind == "daily":
        match = _TIME_RE.match(str(schedule.get("time") or ""))
        if not match:
            return None
        hour, minute = int(match.group(1)), int(match.group(2))
        candidate = after.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if candidate <= after:
            candidate += timedelta(days=1)
        return candidate.isoformat()
    if kind == "once":
        at = _parse_dt(str(schedule.get("at") or ""))
        if at is None or at <= after:
            return None
        return at.isoformat()
    return None


def validate_schedule(schedule: Any) -> tuple[Optional[dict[str, Any]], str]:
    """Return (normalised schedule, error). Pure — unit-tested directly."""
    if not isinstance(schedule, dict):
        return None, "schedule must be an object"
    kind = str(schedule.get("kind") or "")
    if kind == "interval":
        seconds = schedule.get("seconds")
        if not isinstance(seconds, int) or isinstance(seconds, bool):
            return None, "interval schedule needs integer seconds"
        if seconds < MIN_INTERVAL_SECONDS or seconds > MAX_INTERVAL_SECONDS:
            return None, f"interval seconds must be {MIN_INTERVAL_SECONDS}..{MAX_INTERVAL_SECONDS}"
        return {"kind": "interval", "seconds": seconds}, ""
    if kind == "daily":
        value = str(schedule.get("time") or "")
        if not _TIME_RE.match(value):
            return None, "daily schedule needs time HH:MM (24h local/UTC as given)"
        return {"kind": "daily", "time": value}, ""
    if kind == "once":
        at = _parse_dt(str(schedule.get("at") or ""))
        if at is None:
            return None, "once schedule needs an ISO-8601 `at` datetime"
        if at <= _now():
            return None, "once schedule `at` must be in the future"
        return {"kind": "once", "at": at.isoformat()}, ""
    return None, "schedule kind must be interval, daily or once"


class SystemSchedulerPlugin(JarvisPlugin):
    name = "system_scheduler"
    version = "1.0.0"
    capabilities = ("scheduler", "automation", "timers")

    def __init__(self) -> None:
        self._ctx: Optional[PluginContext] = None
        self.enabled = False
        self.require_approval = True
        self.poll_seconds = 5
        self.max_jobs = 50
        self.file: Path = _resolve(DEFAULTS["file"])
        self.audit: Optional[SecurityAuditLog] = None
        self.jobs: list[dict[str, Any]] = []
        self._task: Optional[asyncio.Task] = None
        self._load_error: Optional[str] = None

    # ── lifecycle ───────────────────────────────────────────────────────

    async def setup(self, context: PluginContext) -> None:
        self._ctx = context
        settings = context.settings or {}
        cfg = dict(DEFAULTS)
        cfg.update(_load_plugins_file(settings))
        cfg.update(dict(settings.get("system_scheduler") or {}))
        self.enabled = bool(cfg.get("enabled", False))
        self.require_approval = bool(cfg.get("require_approval", True))
        self.poll_seconds = max(1, min(int(cfg.get("poll_seconds", 5) or 5), 60))
        self.max_jobs = max(1, min(int(cfg.get("max_jobs", 50) or 50), 500))
        self.file = _resolve(str(cfg.get("file", DEFAULTS["file"])))
        self.audit = SecurityAuditLog(_resolve(str(cfg.get("audit_log", DEFAULTS["audit_log"]))))
        self._load_jobs()
        if self.enabled and bool(cfg.get("auto_register_idle_maintenance", False)):
            self._ensure_default_idle_job()
        if self.enabled and self._task is None:
            self._task = asyncio.create_task(self._loop())
        logger.info(
            "Scheduler ready: enabled=%s jobs=%d file=%s poll=%ds",
            self.enabled, len(self.jobs), self.file, self.poll_seconds,
        )

    async def teardown(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        self._ctx = None

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec("schedules.list", "List scheduled jobs.", self._tool_list, safety="safe", category="scheduler"),
            ToolSpec("schedules.get", "Get one scheduled job.", self._tool_get, safety="safe", category="scheduler"),
            ToolSpec("schedules.create", "Create a job (safe/caution tools only).", self._tool_create, safety="caution", category="scheduler"),
            ToolSpec("schedules.delete", "Delete a job.", self._tool_delete, safety="caution", category="scheduler"),
            ToolSpec("schedules.run_now", "Run a job immediately.", self._tool_run_now, safety="caution", category="scheduler"),
            ToolSpec("schedules.set_enabled", "Enable/disable a job.", self._tool_set_enabled, safety="caution", category="scheduler"),
            ToolSpec(
                "schedules.idle_maintenance",
                "Run idle self-maintenance: consolidate memory sessions and check runtime health.",
                self._tool_idle_maintenance,
                safety="safe",
                category="scheduler",
            ),
        ]

    # ── persistence ─────────────────────────────────────────────────────

    def _load_jobs(self) -> None:
        self.jobs = []
        self._load_error = None
        if not self.file.exists():
            return
        try:
            payload = json.loads(self.file.read_text(encoding="utf-8"))
            jobs = payload.get("jobs") if isinstance(payload, dict) else None
            if not isinstance(jobs, list):
                raise ValueError("top-level jobs list missing")
            self.jobs = [j for j in jobs if isinstance(j, dict) and j.get("id")]
        except Exception as exc:  # noqa: BLE001
            self._load_error = str(exc)
            logger.warning("Could not load schedules from %s: %s (starting empty; file left untouched until next save)", self.file, exc)

    def _save_jobs(self) -> None:
        self.file.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1, "jobs": self.jobs}
        tmp = self.file.with_suffix(self.file.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(self.file)

    # ── helpers ─────────────────────────────────────────────────────────

    def _guard(self, action: str, approved: bool) -> Optional[dict[str, Any]]:
        if not self.enabled:
            return {"allowed": False, "decision": "disabled", "reason": "plugin disabled; set enabled: true in configs/plugins.yaml", "action": action}
        if self.require_approval and not approved:
            return {"allowed": False, "decision": "approval_required", "reason": f"{action} requires approved=true", "action": action}
        return None

    def _find(self, job_id: str) -> Optional[dict[str, Any]]:
        for job in self.jobs:
            if job.get("id") == job_id:
                return job
        return None

    def _audit(self, *, action: str, decision: str, params: dict[str, Any], outcome: str, detail: Optional[str] = None) -> None:
        if self.audit is None:
            return
        try:
            self.audit.write(source=self.name, tool=action, decision=decision, arguments=params, outcome=outcome, detail=detail)
        except Exception as exc:  # noqa: BLE001
            logger.debug("audit write failed: %s", exc)

    async def _publish(self, event_type: str, payload: dict[str, Any]) -> None:
        events = getattr(self._ctx, "events", None) if self._ctx else None
        if events is None:
            return
        try:
            await events.publish(event_type, payload, source=self.name)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Failed to publish %s: %s", event_type, exc)

    async def _resolve_safety(self, tool: str) -> Optional[str]:
        resolver = getattr(self._ctx, "tool_resolver", None) if self._ctx else None
        if resolver is None:
            return None
        spec = resolver(tool)
        if asyncio.iscoroutine(spec):
            spec = await spec
        return getattr(spec, "safety", None) if spec is not None else None

    # ── execution ───────────────────────────────────────────────────────

    async def _run_job(self, job: dict[str, Any], *, scheduled: bool) -> dict[str, Any]:
        runner = getattr(self._ctx, "tool_runner", None) if self._ctx else None
        now_iso = _now().isoformat()
        params = {"job": job.get("name"), "tool": job.get("tool"), "scheduled": scheduled}
        if runner is None:
            job["last_run_at"] = now_iso
            job["last_status"] = "error"
            job["last_result_summary"] = "tool runner not attached to plugin context"
            self._audit(action="run", decision="error", params=params, outcome="error", detail="tool runner not attached")
            return {"allowed": False, "decision": "error", "reason": job["last_result_summary"]}
        # Re-check safety at run time: a hand-edited schedules.json or a tool
        # later reclassified dangerous must never become a standing licence.
        safety = await self._resolve_safety(str(job.get("tool") or ""))
        if safety is None or safety == "dangerous":
            reason = (
                "tool safety could not be verified at run time"
                if safety is None
                else f"tool {job.get('tool')!r} is now classified dangerous and cannot run unattended"
            )
            job["last_run_at"] = now_iso
            job["last_status"] = "blocked"
            job["last_result_summary"] = reason[:500]
            self._audit(action="run", decision="blocked", params=params, outcome="blocked", detail=reason)
            await self._publish("schedule.failed", {"job": job.get("name"), "error": reason})
            return {"allowed": False, "decision": "blocked", "reason": reason}
        started = time.perf_counter()
        try:
            run_args = dict(job.get("arguments") or {})
            run_args["approved"] = True
            result = runner(job["tool"], **run_args)
            if asyncio.iscoroutine(result):
                result = await result
        except Exception as exc:  # noqa: BLE001
            job["last_run_at"] = now_iso
            job["last_status"] = "error"
            job["last_result_summary"] = f"{type(exc).__name__}: {exc}"[:500]
            self._audit(action="run", decision="error", params=params, outcome="error", detail=job["last_result_summary"])
            await self._publish("schedule.failed", {"job": job.get("name"), "error": job["last_result_summary"]})
            return {"allowed": False, "decision": "error", "reason": job["last_result_summary"]}
        blocked = isinstance(result, dict) and result.get("allowed") is False
        job["last_run_at"] = now_iso
        job["run_count"] = int(job.get("run_count") or 0) + 1
        job["last_duration_ms"] = round((time.perf_counter() - started) * 1000, 1)
        job["last_status"] = "blocked" if blocked else "ok"
        job["last_result_summary"] = str(redact(result))[:500]
        schedule = job.get("schedule") or {}
        job["next_run_at"] = compute_next_run(schedule, after=_now(), last_run_at=now_iso)
        if schedule.get("kind") == "once" and job["next_run_at"] is None:
            job["enabled"] = False
        self._audit(
            action="run",
            decision="allowed",
            params=params,
            outcome=job["last_status"],
            detail=None if not blocked else str(redact(result))[:300],
        )
        await self._publish("schedule.ran", {"job": job.get("name"), "tool": job.get("tool"), "status": job["last_status"]})
        return {"allowed": True, "status": job["last_status"], "result": result}

    async def _loop(self) -> None:
        while True:
            try:
                now = _now()
                due = [
                    job for job in self.jobs
                    if job.get("enabled") and job.get("next_run_at") and (_parse_dt(str(job["next_run_at"])) or now) <= now
                ]
                for job in due:
                    await self._run_job(job, scheduled=True)
                if due:
                    self._save_jobs()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("scheduler loop error: %s", exc)
            await asyncio.sleep(self.poll_seconds)

    # ── tools ───────────────────────────────────────────────────────────

    async def _tool_list(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "loop_running": self._task is not None and not self._task.done(),
            "count": len(self.jobs),
            "load_error": self._load_error,
            "file": str(self.file),
            "jobs": list(self.jobs),
        }

    async def _tool_get(self, job_id: str = "") -> dict[str, Any]:
        job = self._find(str(job_id or ""))
        if job is None:
            return {"available": False, "reason": f"unknown job {job_id!r}"}
        return {"available": True, "job": dict(job)}

    async def _tool_create(
        self,
        name: str = "",
        tool: str = "",
        schedule: Any = None,
        arguments: Optional[dict[str, Any]] = None,
        approved: bool = False,
    ) -> dict[str, Any]:
        action = "create"
        params = {"name": name, "tool": tool}
        blocked = self._guard(action, approved)
        if blocked is not None:
            self._audit(action=action, decision=blocked["decision"], params=params, outcome="blocked", detail=blocked["reason"])
            return blocked
        if not _NAME_RE.match(str(name or "")):
            reason = "name must be 1-64 chars of letters, digits, space, _ or -"
            self._audit(action=action, decision="invalid", params=params, outcome="blocked", detail=reason)
            return {"allowed": False, "decision": "invalid", "reason": reason, "action": action}
        if any(j.get("name") == name for j in self.jobs):
            reason = f"a job named {name!r} already exists"
            self._audit(action=action, decision="duplicate", params=params, outcome="blocked", detail=reason)
            return {"allowed": False, "decision": "duplicate", "reason": reason, "action": action}
        if len(self.jobs) >= self.max_jobs:
            reason = f"job limit reached ({self.max_jobs})"
            self._audit(action=action, decision="limit", params=params, outcome="blocked", detail=reason)
            return {"allowed": False, "decision": "limit", "reason": reason, "action": action}
        if not isinstance(tool, str) or "." not in tool:
            reason = "tool must be a dotted tool name like system.info"
            self._audit(action=action, decision="invalid", params=params, outcome="blocked", detail=reason)
            return {"allowed": False, "decision": "invalid", "reason": reason, "action": action}
        args = arguments or {}
        if not isinstance(args, dict):
            reason = "arguments must be an object"
            self._audit(action=action, decision="invalid", params=params, outcome="blocked", detail=reason)
            return {"allowed": False, "decision": "invalid", "reason": reason, "action": action}
        try:
            if len(json.dumps(args)) > 8000:
                raise ValueError("arguments too large (max 8000 bytes JSON)")
        except (TypeError, ValueError) as exc:
            reason = str(exc)
            self._audit(action=action, decision="invalid", params=params, outcome="blocked", detail=reason)
            return {"allowed": False, "decision": "invalid", "reason": reason, "action": action}
        normalised, error = validate_schedule(schedule)
        if normalised is None:
            self._audit(action=action, decision="invalid", params=params, outcome="blocked", detail=error)
            return {"allowed": False, "decision": "invalid", "reason": error, "action": action}
        safety = await self._resolve_safety(tool)
        if safety is None:
            reason = f"unknown tool {tool!r}"
            self._audit(action=action, decision="unknown_tool", params=params, outcome="blocked", detail=reason)
            return {"allowed": False, "decision": "unknown_tool", "reason": reason, "action": action}
        if safety == "dangerous":
            reason = f"tool {tool!r} is dangerous and cannot be scheduled unattended"
            self._audit(action=action, decision="blocked_policy", params=params, outcome="blocked", detail=reason)
            return {"allowed": False, "decision": "blocked_policy", "reason": reason, "action": action}
        now_iso = _now().isoformat()
        job: dict[str, Any] = {
            "id": uuid.uuid4().hex[:16],
            "name": name,
            "tool": tool,
            "safety": safety,
            "arguments": args,
            "schedule": normalised,
            "enabled": True,
            "created_at": now_iso,
            "next_run_at": compute_next_run(normalised, after=_now()),
            "last_run_at": None,
            "last_status": None,
            "last_result_summary": None,
            "run_count": 0,
        }
        self.jobs.append(job)
        self._save_jobs()
        self._audit(action=action, decision="allowed", params={**params, "id": job["id"], "schedule": normalised}, outcome="ok")
        await self._publish("schedule.created", {"job": name, "id": job["id"], "next_run_at": job["next_run_at"]})
        return {"allowed": True, "job": dict(job)}

    async def _tool_delete(self, job_id: str = "", approved: bool = False) -> dict[str, Any]:
        action = "delete"
        job = self._find(str(job_id or ""))
        params = {"job": (job or {}).get("name"), "id": job_id}
        blocked = self._guard(action, approved)
        if blocked is not None:
            self._audit(action=action, decision=blocked["decision"], params=params, outcome="blocked", detail=blocked["reason"])
            return blocked
        if job is None:
            return {"allowed": False, "decision": "not_found", "reason": f"unknown job {job_id!r}", "action": action}
        self.jobs = [j for j in self.jobs if j.get("id") != job_id]
        self._save_jobs()
        self._audit(action=action, decision="allowed", params=params, outcome="ok")
        await self._publish("schedule.deleted", {"job": job.get("name"), "id": job_id})
        return {"allowed": True, "deleted": job_id, "job": job.get("name")}

    async def _tool_run_now(self, job_id: str = "", approved: bool = False) -> dict[str, Any]:
        action = "run_now"
        job = self._find(str(job_id or ""))
        params = {"job": (job or {}).get("name"), "id": job_id}
        blocked = self._guard(action, approved)
        if blocked is not None:
            self._audit(action=action, decision=blocked["decision"], params=params, outcome="blocked", detail=blocked["reason"])
            return blocked
        if job is None:
            return {"allowed": False, "decision": "not_found", "reason": f"unknown job {job_id!r}", "action": action}
        result = await self._run_job(job, scheduled=False)
        self._save_jobs()
        return {"allowed": result.get("allowed", False), "job": dict(job), "run": result}

    async def _tool_set_enabled(self, job_id: str = "", enabled: bool = True, approved: bool = False) -> dict[str, Any]:
        action = "set_enabled"
        job = self._find(str(job_id or ""))
        params = {"job": (job or {}).get("name"), "id": job_id, "enabled": bool(enabled)}
        blocked = self._guard(action, approved)
        if blocked is not None:
            self._audit(action=action, decision=blocked["decision"], params=params, outcome="blocked", detail=blocked["reason"])
            return blocked
        if job is None:
            return {"allowed": False, "decision": "not_found", "reason": f"unknown job {job_id!r}", "action": action}
        job["enabled"] = bool(enabled)
        if job["enabled"] and not job.get("next_run_at"):
            job["next_run_at"] = compute_next_run(job.get("schedule") or {}, after=_now(), last_run_at=job.get("last_run_at"))
        self._save_jobs()
        self._audit(action=action, decision="allowed", params=params, outcome="ok")
        await self._publish("schedule.toggled", {"job": job.get("name"), "enabled": bool(enabled)})
        return {"allowed": True, "job": dict(job)}

    def _ensure_default_idle_job(self) -> None:
        if any(j.get("tool") == "schedules.idle_maintenance" for j in self.jobs):
            return
        if len(self.jobs) >= self.max_jobs:
            return
        now = _now()
        sched = {"kind": "interval", "seconds": 900}
        self.jobs.append(
            {
                "id": "idle-self-maintenance",
                "name": "idle-self-maintenance",
                "tool": "schedules.idle_maintenance",
                "safety": "safe",
                "arguments": {"limit_sessions": 10, "min_idle_seconds": 60},
                "schedule": sched,
                "enabled": True,
                "created_at": now.isoformat(),
                "next_run_at": compute_next_run(sched, after=now),
                "last_run_at": None,
                "last_status": None,
                "last_result_summary": None,
                "run_count": 0,
            }
        )
        self._save_jobs()

    async def _tool_idle_maintenance(self, limit_sessions: int = 10, min_idle_seconds: float = 0.0) -> dict[str, Any]:
        from jarvis_one.platform.system_ops import get_user_idle_seconds

        idle_sec = get_user_idle_seconds()
        threshold = float(min_idle_seconds or 0.0)
        if threshold > 0 and idle_sec is not None and idle_sec < threshold:
            return {"allowed": True, "ok": True, "skipped": "user_active", "idle_seconds": idle_sec}
        mem = getattr(self._ctx, "memory", None) if self._ctx else None
        consolidated: dict[str, Any] = {"ok": False, "reason": "memory unavailable"}
        if mem is not None and hasattr(mem, "consolidate_all"):
            consolidated = await asyncio.to_thread(mem.consolidate_all, limit_sessions=max(1, int(limit_sessions or 10)))
        elif mem is not None and hasattr(mem, "consolidate"):
            consolidated = await asyncio.to_thread(mem.consolidate, "default")

        # Refresh Sleep-Time <working_brief>, curate learned skills, refresh AST code graph,
        # apply biomimetic importance decay, and run bounded offline harness evolution.
        sleep_result: dict[str, Any] = {}
        curate_result: dict[str, Any] = {}
        graph_result: dict[str, Any] = {}
        bio_decay_result: dict[str, Any] = {}
        harness_result: dict[str, Any] = {}
        try:
            from jarvis_one.platform.biomimetic_memory import BiomimeticMemory
            from jarvis_one.platform.code_graph import CodeGraph
            from jarvis_one.platform.critic_harness import HarnessEvolver
            from jarvis_one.platform.skill_loop import SkillLoop
            from jarvis_one.platform.sleep_compute import SleepTimeCompute

            sleep_result = await asyncio.to_thread(SleepTimeCompute().compile_deterministic, mem)
            curate_result = await asyncio.to_thread(SkillLoop().curate)
            graph_result = await asyncio.to_thread(CodeGraph().index_directory)
            bio_decay_result = await asyncio.to_thread(BiomimeticMemory().apply_decay)
            harness_result = await asyncio.to_thread(HarnessEvolver().evolve_step, label="idle-maintenance")
        except Exception as exc:  # noqa: BLE001
            logger.debug("idle maintenance 5-layer refresh failed: %s", exc)

        self._audit(
            action="idle_maintenance",
            decision="allowed",
            params={"limit_sessions": int(limit_sessions or 10)},
            outcome="ok" if consolidated.get("ok", True) else "error",
        )
        payload = {
            "consolidated": consolidated,
            "idle_seconds": idle_sec,
            "sleep_brief_id": sleep_result.get("id"),
            "skills_archived": curate_result.get("archived") or [],
            "code_graph_indexed": graph_result.get("indexed_files", 0),
            "biomimetic_decayed": bio_decay_result.get("decayed", 0),
            "biomimetic_pruned": bio_decay_result.get("pruned", 0),
            "harness_score": harness_result.get("score"),
        }
        await self._publish("scheduler.idle_maintenance", payload)
        return {"allowed": True, "ok": True, **payload}

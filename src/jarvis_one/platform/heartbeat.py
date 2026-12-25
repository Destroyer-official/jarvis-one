"""Proactive Heartbeat Daemon & OS Event Watchers (Wave 1)."""
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import psutil

from .paths import DATA_DIR, REPO_ROOT

logger = logging.getLogger("jarvis_one.platform.heartbeat")


class HeartbeatDaemon:
    """Periodic proactive health/OS/Git watcher that emits alerts and digests."""

    def __init__(
        self,
        *,
        db_path: Optional[Path] = None,
        events: Any = None,
        interval_seconds: float = 300.0,
        ram_alert_pct: float = 88.0,
        disk_alert_pct: float = 92.0,
        ram_critical_pct: float = 95.0,
        disk_critical_pct: float = 97.0,
        cooldown_seconds: float = 1800.0,
        downloads_dir: Optional[Path] = None,
        repo_root: Optional[Path] = None,
        notify_fn: Optional[Callable[[dict[str, Any]], Any]] = None,
        escalate_fn: Optional[Callable[[dict[str, Any]], Any]] = None,
    ) -> None:
        self.db_path = Path(db_path) if db_path else (DATA_DIR / "memory" / "heartbeat.sqlite")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.events = events
        self.interval_seconds = max(10.0, float(interval_seconds))
        self.ram_alert_pct = float(ram_alert_pct)
        self.disk_alert_pct = float(disk_alert_pct)
        self.ram_critical_pct = float(ram_critical_pct)
        self.disk_critical_pct = float(disk_critical_pct)
        self.cooldown_seconds = max(0.0, float(cooldown_seconds))
        self.downloads_dir = Path(downloads_dir) if downloads_dir else (Path.home() / "Downloads")
        self.repo_root = Path(repo_root) if repo_root else REPO_ROOT
        self.notify_fn = notify_fn
        self.escalate_fn = escalate_fn
        self._last_alert_ts: dict[str, float] = {}
        self._task: Optional[asyncio.Task[None]] = None
        self._running = False
        self._last_tick: Optional[dict[str, Any]] = None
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
                CREATE TABLE IF NOT EXISTS heartbeat_alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    message TEXT NOT NULL,
                    details_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_hb_created ON heartbeat_alerts(created_at DESC);
                """
            )

    def _record_alert(self, kind: str, severity: str, message: str, details: dict[str, Any]) -> Optional[dict[str, Any]]:
        now_mono = datetime.now(timezone.utc).timestamp()
        dedup_key = f"{kind}:{details.get('mountpoint', '')}"
        last_ts = self._last_alert_ts.get(dedup_key)
        if last_ts is not None and (now_mono - last_ts) < self.cooldown_seconds:
            return None
        self._last_alert_ts[dedup_key] = now_mono
        ts = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO heartbeat_alerts (kind, severity, message, details_json, created_at) VALUES (?, ?, ?, ?, ?)",
                (kind, severity, message, json.dumps(details, default=str), ts),
            )
            alert_id = cur.lastrowid
        return {"id": alert_id, "kind": kind, "severity": severity, "message": message, "details": details, "created_at": ts}

    def list_alerts(self, limit: int = 20) -> list[dict[str, Any]]:
        cap = max(1, min(int(limit or 20), 200))
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, kind, severity, message, details_json, created_at FROM heartbeat_alerts ORDER BY id DESC LIMIT ?",
                (cap,),
            ).fetchall()
        out = []
        for r in rows:
            try:
                details = json.loads(r["details_json"] or "{}")
            except Exception:
                details = {}
            out.append({
                "id": r["id"],
                "kind": r["kind"],
                "severity": r["severity"],
                "message": r["message"],
                "details": details,
                "created_at": r["created_at"],
            })
        return out

    def check_os_snapshot(self) -> dict[str, Any]:
        """Inspect RAM, disk usage, Downloads file count, and Git dirty state."""
        ram_pct = float(psutil.virtual_memory().percent)
        disks: list[dict[str, Any]] = []
        for part in psutil.disk_partitions(all=False):
            try:
                usage = psutil.disk_usage(part.mountpoint)
                disks.append({
                    "mountpoint": part.mountpoint,
                    "percent": float(usage.percent),
                    "free_gb": round(usage.free / (1024 ** 3), 2),
                })
            except Exception:
                continue

        downloads_count = 0
        if self.downloads_dir.is_dir():
            try:
                downloads_count = sum(1 for p in self.downloads_dir.iterdir() if p.is_file())
            except OSError:
                downloads_count = 0

        git_dirty_count = 0
        try:
            res = subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=str(self.repo_root),
                capture_output=True,
                text=True,
                timeout=3.0,
            )
            if res.returncode == 0:
                git_dirty_count = len([ln for ln in res.stdout.splitlines() if ln.strip()])
        except Exception:
            git_dirty_count = 0

        return {
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "ram_percent": ram_pct,
            "disks": disks,
            "downloads_files": downloads_count,
            "git_dirty_files": git_dirty_count,
        }

    async def tick_once(self) -> dict[str, Any]:
        """Run one proactive heartbeat check, persist any alerts, and emit events."""
        snap = await asyncio.to_thread(self.check_os_snapshot)
        alerts: list[dict[str, Any]] = []

        if snap["ram_percent"] >= self.ram_alert_pct:
            sev = "critical" if snap["ram_percent"] >= self.ram_critical_pct else "warning"
            rec = self._record_alert(
                "ram_high",
                sev,
                f"RAM usage is high: {snap['ram_percent']:.1f}% (>= {self.ram_alert_pct:.0f}%)",
                {"ram_percent": snap["ram_percent"]},
            )
            if rec is not None:
                alerts.append(rec)
        for d in snap["disks"]:
            if d["percent"] >= self.disk_alert_pct:
                sev = "critical" if d["percent"] >= self.disk_critical_pct else "warning"
                rec = self._record_alert(
                    "disk_high",
                    sev,
                    f"Disk {d['mountpoint']} is {d['percent']:.1f}% full ({d['free_gb']} GB free)",
                    d,
                )
                if rec is not None:
                    alerts.append(rec)

        if self.events is not None and hasattr(self.events, "publish"):
            for alert in alerts:
                try:
                    await self.events.publish("heartbeat.alert", alert)
                except Exception:
                    pass
            try:
                await self.events.publish("heartbeat.tick", snap)
            except Exception:
                pass

        if alerts and callable(self.notify_fn):
            for alert in alerts:
                try:
                    out = self.notify_fn(alert)
                    if asyncio.iscoroutine(out):
                        await out
                except Exception:
                    pass
        if alerts and callable(self.escalate_fn):
            for alert in alerts:
                if alert.get("severity") == "critical":
                    try:
                        out = self.escalate_fn(alert)
                        if asyncio.iscoroutine(out):
                            await out
                    except Exception:
                        pass

        summary = {"snapshot": snap, "alerts_triggered": alerts}
        self._last_tick = summary
        return summary

    def status(self) -> dict[str, Any]:
        return {
            "running": self._running,
            "interval_seconds": self.interval_seconds,
            "ram_alert_pct": self.ram_alert_pct,
            "disk_alert_pct": self.disk_alert_pct,
            "db_path": str(self.db_path),
            "last_tick": self._last_tick,
        }

    async def _loop(self) -> None:
        while self._running:
            try:
                await self.tick_once()
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                logger.debug("Heartbeat tick error: %s", exc)
            await asyncio.sleep(self.interval_seconds)

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        try:
            loop = asyncio.get_running_loop()
            self._task = loop.create_task(self._loop())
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

"""Background system metrics monitor.

While enabled, polls `system_ops.get_system_info()` on an interval, keeps a
bounded in-memory history, publishes `system.metrics` events, and — only
when `notify_on_breach` is set — shows a desktop notification when CPU,
memory or disk cross their configured thresholds (rate-limited per metric).
Disabled by default; sampling itself is read-only.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any, Callable, Optional

import yaml

from jarvis_one.platform import system_ops
from jarvis_one.platform.paths import REPO_ROOT
from jarvis_one.platform.plugin import JarvisPlugin, PluginContext, ToolSpec

logger = logging.getLogger("jarvis_one.plugins.system_monitor")

DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "poll_seconds": 10,
    "history_size": 120,
    "notify_on_breach": False,
    "notify_cooldown_seconds": 300,
    "thresholds": {"cpu_percent": 90, "memory_percent": 90, "disk_percent": 95},
}


def _load_plugins_file(settings: dict[str, Any]) -> dict[str, Any]:
    path = REPO_ROOT / "configs" / "plugins.yaml"
    try:
        payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not read %s: %s", path, exc)
        return {}
    entry = (payload.get("plugins") or {}).get("system_monitor") if isinstance(payload, dict) else None
    return dict(entry) if isinstance(entry, dict) else {}


def extract_sample(info: dict[str, Any]) -> dict[str, Any]:
    cpu = info.get("cpu") or {}
    memory = info.get("memory") or {}
    disk = info.get("disk") or {}
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "cpu_percent": cpu.get("percent"),
        "memory_percent": memory.get("percent"),
        "disk_percent": disk.get("percent"),
        "uptime_seconds": info.get("uptime_seconds"),
        "battery_percent": (info.get("battery") or {}).get("percent") if isinstance(info.get("battery"), dict) else None,
    }


def find_breaches(sample: dict[str, Any], thresholds: dict[str, Any]) -> list[dict[str, Any]]:
    breaches: list[dict[str, Any]] = []
    for metric, threshold in (thresholds or {}).items():
        value = sample.get(metric)
        if threshold is None or value is None:
            continue
        try:
            if float(value) > float(threshold):
                breaches.append({"metric": metric, "value": value, "threshold": threshold})
        except (TypeError, ValueError):
            continue
    return breaches


class SystemMonitorPlugin(JarvisPlugin):
    name = "system_monitor"
    version = "1.0.0"
    capabilities = ("monitoring", "system", "metrics")

    def __init__(self) -> None:
        self._ctx: Optional[PluginContext] = None
        self.enabled = False
        self.poll_seconds = 10
        self.history_size = 120
        self.notify_on_breach = False
        self.notify_cooldown_seconds = 300
        self.thresholds: dict[str, Any] = dict(DEFAULTS["thresholds"])
        self.history: list[dict[str, Any]] = []
        self._task: Optional[asyncio.Task] = None
        self._last_notify: dict[str, float] = {}
        # Injectable seams for tests.
        self.info_fn: Callable[[], dict[str, Any]] = system_ops.get_system_info
        self.notify_fn: Callable[..., Any] = system_ops.notify

    async def setup(self, context: PluginContext) -> None:
        self._ctx = context
        settings = context.settings or {}
        cfg = dict(DEFAULTS)
        cfg.update(_load_plugins_file(settings))
        cfg.update(dict(settings.get("system_monitor") or {}))
        self.enabled = bool(cfg.get("enabled", False))
        self.poll_seconds = max(2, min(int(cfg.get("poll_seconds", 10) or 10), 3600))
        self.history_size = max(1, min(int(cfg.get("history_size", 120) or 120), 1000))
        self.notify_on_breach = bool(cfg.get("notify_on_breach", False))
        self.notify_cooldown_seconds = max(0, int(cfg.get("notify_cooldown_seconds", 300) or 0))
        thresholds = dict(DEFAULTS["thresholds"])
        if isinstance(cfg.get("thresholds"), dict):
            thresholds.update(cfg["thresholds"])
        self.thresholds = thresholds
        if self.enabled and self._task is None:
            self._task = asyncio.create_task(self._loop())
        logger.info("System monitor ready: enabled=%s poll=%ds thresholds=%s", self.enabled, self.poll_seconds, self.thresholds)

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
            ToolSpec("monitor.status", "Monitor state, thresholds and last sample.", self._tool_status, safety="safe", category="system"),
            ToolSpec("monitor.history", "Recent metric samples.", self._tool_history, safety="safe", category="system"),
            ToolSpec("monitor.sample_now", "Take one sample immediately.", self._tool_sample_now, safety="safe", category="system"),
        ]

    async def _publish(self, event_type: str, payload: dict[str, Any]) -> None:
        events = getattr(self._ctx, "events", None) if self._ctx else None
        if events is None:
            return
        try:
            await events.publish(event_type, payload, source=self.name)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Failed to publish %s: %s", event_type, exc)

    async def _sample_once(self) -> dict[str, Any]:
        info = self.info_fn()
        sample = extract_sample(info if isinstance(info, dict) else {})
        breaches = find_breaches(sample, self.thresholds)
        sample["breaches"] = breaches
        self.history.append(sample)
        if len(self.history) > self.history_size:
            self.history = self.history[-self.history_size :]
        await self._publish("system.metrics", {k: sample[k] for k in ("cpu_percent", "memory_percent", "disk_percent", "timestamp")})
        if breaches:
            await self._publish("system.alert", {"breaches": breaches})
            if self.notify_on_breach:
                now = time.time()
                for breach in breaches:
                    metric = breach["metric"]
                    if now - self._last_notify.get(metric, 0.0) < self.notify_cooldown_seconds:
                        continue
                    self._last_notify[metric] = now
                    try:
                        await asyncio.to_thread(
                            self.notify_fn,
                            "JARVIS ONE system alert",
                            f"{metric} is at {breach['value']}% (threshold {breach['threshold']}%)",
                        )
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("monitor notify failed: %s", exc)
        return sample

    async def _loop(self) -> None:
        while True:
            try:
                await self._sample_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("monitor loop error: %s", exc)
            await asyncio.sleep(self.poll_seconds)

    async def _tool_status(self) -> dict[str, Any]:
        last = self.history[-1] if self.history else None
        return {
            "enabled": self.enabled,
            "running": self._task is not None and not self._task.done(),
            "poll_seconds": self.poll_seconds,
            "thresholds": dict(self.thresholds),
            "notify_on_breach": self.notify_on_breach,
            "notify_cooldown_seconds": self.notify_cooldown_seconds,
            "samples": len(self.history),
            "last_sample": last,
            "current_breaches": (last or {}).get("breaches", []),
        }

    async def _tool_history(self, limit: int = 50) -> dict[str, Any]:
        count = max(1, min(int(limit or 50), self.history_size))
        return {"available": True, "samples": list(self.history[-count:])}

    async def _tool_sample_now(self) -> dict[str, Any]:
        sample = await self._sample_once()
        return {"available": True, "sample": sample}

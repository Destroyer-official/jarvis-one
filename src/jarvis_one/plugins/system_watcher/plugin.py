"""Folder watcher plugin (watchdog).

Watches configured directories (relative to the user home, or absolute
inside the repo/home) and records file created/deleted/modified/moved
events in a bounded in-memory buffer, publishing `system.file_event` on
the event bus. Optionally shows a desktop notification per event
(debounced). Disabled by default; nothing is watched until enabled or
started with approval.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import yaml

try:
    from watchdog.events import FileSystemEventHandler
    from watchdog.observers import Observer

    _WATCHDOG_AVAILABLE = True
except ImportError:  # pragma: no cover - watchdog ships in core requirements
    FileSystemEventHandler = object  # type: ignore[assignment,misc]
    Observer = None  # type: ignore[assignment]
    _WATCHDOG_AVAILABLE = False

from jarvis_one.platform import system_ops
from jarvis_one.platform.paths import REPO_ROOT
from jarvis_one.platform.plugin import JarvisPlugin, PluginContext, ToolSpec

logger = logging.getLogger("jarvis_one.plugins.system_watcher")

DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "require_approval": True,
    "paths": ["Documents", "Downloads"],
    "recursive": False,
    "notify_on_event": False,
    "debounce_seconds": 5,
    "events": {"created": True, "deleted": True, "modified": True, "moved": True},
}


def _load_plugins_file(settings: dict[str, Any]) -> dict[str, Any]:
    path = REPO_ROOT / "configs" / "plugins.yaml"
    try:
        payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not read %s: %s", path, exc)
        return {}
    entry = (payload.get("plugins") or {}).get("system_watcher") if isinstance(payload, dict) else None
    return dict(entry) if isinstance(entry, dict) else {}


class _Handler(FileSystemEventHandler):
    def __init__(self, plugin: "SystemWatcherPlugin") -> None:
        self._plugin = plugin

    def on_created(self, event):  # noqa: ANN001
        self._plugin._record("created", event)

    def on_deleted(self, event):  # noqa: ANN001
        self._plugin._record("deleted", event)

    def on_modified(self, event):  # noqa: ANN001
        self._plugin._record("modified", event)

    def on_moved(self, event):  # noqa: ANN001
        self._plugin._record("moved", event)


class SystemWatcherPlugin(JarvisPlugin):
    name = "system_watcher"
    version = "1.0.0"
    capabilities = ("watcher", "files", "events")

    def __init__(self) -> None:
        self._ctx: Optional[PluginContext] = None
        self.enabled = False
        self.require_approval = True
        self.paths: list[str] = list(DEFAULTS["paths"])
        self.recursive = False
        self.notify_on_event = False
        self.debounce_seconds = 5
        self.event_kinds: dict[str, bool] = dict(DEFAULTS["events"])
        self._observer: Any = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self.events_buffer: deque[dict[str, Any]] = deque(maxlen=50)
        self.events_seen = 0
        self._last_notify: dict[str, float] = {}
        # Injectable seams for tests.
        self.observer_factory: Callable[[], Any] = lambda: Observer()
        self.notify_fn: Callable[..., Any] = system_ops.notify

    # ── lifecycle ───────────────────────────────────────────────────────

    async def setup(self, context: PluginContext) -> None:
        self._ctx = context
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None
        settings = context.settings or {}
        cfg = dict(DEFAULTS)
        cfg.update(_load_plugins_file(settings))
        cfg.update(dict(settings.get("system_watcher") or {}))
        self.enabled = bool(cfg.get("enabled", False))
        self.require_approval = bool(cfg.get("require_approval", True))
        sys_cfg = settings.get("system_os") if isinstance(settings, dict) else None
        self.full_pc_access = bool(
            cfg.get("full_pc_access")
            or (isinstance(sys_cfg, dict) and sys_cfg.get("full_pc_access"))
            or False
        )
        paths = cfg.get("paths") or []
        self.paths = [str(p) for p in paths] if isinstance(paths, list) else []
        self.recursive = bool(cfg.get("recursive", False))
        self.notify_on_event = bool(cfg.get("notify_on_event", False))
        self.debounce_seconds = max(0, int(cfg.get("debounce_seconds", 5) or 0))
        kinds = dict(DEFAULTS["events"])
        if isinstance(cfg.get("events"), dict):
            kinds.update(cfg["events"])
        self.event_kinds = {str(k): bool(v) for k, v in kinds.items()}
        logger.info("Watcher ready: enabled=%s paths=%s watchdog=%s", self.enabled, self.paths, _WATCHDOG_AVAILABLE)
        if self.enabled:
            started = self._start_watching()
            if not started.get("ok"):
                logger.warning("Watcher did not start: %s", started.get("reason"))

    async def teardown(self) -> None:
        self._stop_watching()
        self._ctx = None
        self._loop = None

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec("watcher.status", "Watcher state and configured paths.", self._tool_status, safety="safe", category="system"),
            ToolSpec("watcher.events", "Recent file events (bounded buffer).", self._tool_events, safety="safe", category="system"),
            ToolSpec("watcher.start", "Start watching (approval).", self._tool_start, safety="caution", category="system"),
            ToolSpec("watcher.stop", "Stop watching (approval).", self._tool_stop, safety="caution", category="system"),
        ]

    # ── internals ───────────────────────────────────────────────────────

    def _resolve_watch_path(self, value: str) -> Optional[Path]:
        raw = str(value).strip()
        if len(raw) == 2 and raw[0].isalpha() and raw[1] == ":":
            raw += "\\"
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = Path.home() / path
        resolved = path.resolve()
        if getattr(self, "full_pc_access", False):
            return resolved if resolved.is_dir() else None
        roots = [REPO_ROOT.resolve(), Path.home().resolve()]
        if any(resolved == root or root in resolved.parents for root in roots) and resolved.is_dir():
            return resolved
        return None

    def _start_watching(self) -> dict[str, Any]:
        if not _WATCHDOG_AVAILABLE or Observer is None:
            return {"ok": False, "running": False, "reason": "watchdog is not installed"}
        if self._observer is not None:
            return {"ok": True, "running": True, "reason": "already running"}
        watched: list[Path] = []
        for value in self.paths:
            resolved = self._resolve_watch_path(value)
            if resolved is not None:
                watched.append(resolved)
            else:
                logger.warning("Watcher path skipped (missing or outside home/repo): %s", value)
        if not watched:
            return {"ok": False, "running": False, "reason": "no valid watch paths configured"}
        try:
            observer = self.observer_factory()
            handler = _Handler(self)
            for path in watched:
                observer.schedule(handler, str(path), recursive=self.recursive)
            observer.start()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "running": False, "reason": str(exc)}
        self._observer = observer
        return {"ok": True, "running": True, "watches": [str(p) for p in watched]}

    def _stop_watching(self) -> dict[str, Any]:
        if self._observer is None:
            return {"ok": True, "running": False}
        observer = self._observer
        self._observer = None
        try:
            observer.stop()
            observer.join(timeout=2)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "running": False, "reason": str(exc)}
        return {"ok": True, "running": False}

    def _record(self, kind: str, event: Any) -> None:
        if not self.event_kinds.get(kind, True):
            return
        src = str(getattr(event, "src_path", "") or "")
        dest = str(getattr(event, "dest_path", "") or "")
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "kind": kind,
            "path": src,
            "name": Path(src).name if src else "",
            "dest_name": Path(dest).name if dest else None,
            "is_dir": bool(getattr(event, "is_directory", False)),
        }
        self.events_buffer.append(record)
        self.events_seen += 1
        events = getattr(self._ctx, "events", None) if self._ctx else None
        if events is not None and self._loop is not None and self._loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(
                    events.publish("system.file_event", record, source=self.name),
                    self._loop,
                )
            except Exception as exc:  # noqa: BLE001
                logger.debug("watcher publish failed: %s", exc)
        if self.notify_on_event:
            key = f"{kind}:{record['name']}"
            now = time.time()
            if now - self._last_notify.get(key, 0.0) >= self.debounce_seconds:
                self._last_notify[key] = now
                try:
                    self.notify_fn("JARVIS file event", f"{kind}: {record['name']}")
                except Exception as exc:  # noqa: BLE001
                    logger.debug("watcher notify failed: %s", exc)

    def _guard(self, action: str, approved: bool) -> Optional[dict[str, Any]]:
        if self.require_approval and not approved:
            return {"allowed": False, "decision": "approval_required", "reason": f"{action} requires approved=true", "action": action}
        return None

    # ── tools ───────────────────────────────────────────────────────────

    async def _tool_status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "running": self._observer is not None,
            "watchdog_available": _WATCHDOG_AVAILABLE,
            "paths": list(self.paths),
            "recursive": self.recursive,
            "event_kinds": dict(self.event_kinds),
            "notify_on_event": self.notify_on_event,
            "events_seen": self.events_seen,
            "last_event": self.events_buffer[-1] if self.events_buffer else None,
        }

    async def _tool_events(self, limit: int = 50) -> dict[str, Any]:
        count = max(1, min(int(limit or 50), 50))
        return {"available": True, "events": list(self.events_buffer)[-count:]}

    async def _tool_start(self, approved: bool = False) -> dict[str, Any]:
        blocked = self._guard("watcher_start", approved)
        if blocked is not None:
            return blocked
        return {"allowed": True, **self._start_watching()}

    async def _tool_stop(self, approved: bool = False) -> dict[str, Any]:
        blocked = self._guard("watcher_stop", approved)
        if blocked is not None:
            return blocked
        return {"allowed": True, **self._stop_watching()}

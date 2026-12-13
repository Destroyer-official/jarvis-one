"""OS / system level plugin: info, processes, apps, clipboard, files,
notifications, launching, shell, power and autostart.

Read-only tools (`system.info`, `system.processes`, ...) work while the
plugin is disabled, mirroring `model_backends`; every mutating or sensitive
tool requires the plugin enabled **and** `approved=true`, and is written to
the system audit log with secrets and payloads redacted. Output and typed
text are never audited — only lengths, hosts and argv[0].
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Optional

import yaml

from jarvis_one.platform import system_ops
from jarvis_one.platform.auditlog import SecurityAuditLog
from jarvis_one.platform.paths import REPO_ROOT
from jarvis_one.platform.plugin import JarvisPlugin, PluginContext, ToolSpec
from jarvis_one.platform.system_ops import (
    MAX_OUTPUT_CHARS,
    clipboard_read,
    clipboard_write,
    execute_power,
    get_system_info,
    installed_apps,
    list_disks,
    list_processes,
    list_user_files,
    network_info,
    open_target,
    power_plan,
    process_detail,
    running_windows,
    terminate_process,
    user_info,
)

logger = logging.getLogger("jarvis_one.plugins.system_os")

DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "require_approval": True,
    "audit_log": "data/logs/system_audit.jsonl",
    "max_shell_timeout": 120,
}

CRITICAL_PIDS = {0, 1, 4}
MAX_CLIPBOARD_CHARS = 100_000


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
    entry = (payload.get("plugins") or {}).get("system_os") if isinstance(payload, dict) else None
    return dict(entry) if isinstance(entry, dict) else {}


class SystemOSPlugin(JarvisPlugin):
    name = "system_os"
    version = "1.0.0"
    capabilities = ("system", "os", "processes", "clipboard", "power")

    def __init__(self) -> None:
        self._ctx: Optional[PluginContext] = None
        self.enabled = False
        self.require_approval = True
        self.max_shell_timeout = 120
        self.audit: Optional[SecurityAuditLog] = None
        # Injectable seams (same pattern as automation_desktop).
        self.run_factory: Callable[..., Any] = subprocess.run
        self.popen_factory: Callable[..., Any] = subprocess.Popen
        self.process_factory: Optional[Callable[[int], Any]] = None

    # ── lifecycle ───────────────────────────────────────────────────────

    async def setup(self, context: PluginContext) -> None:
        self._ctx = context
        settings = context.settings or {}
        cfg = dict(DEFAULTS)
        cfg.update(_load_plugins_file(settings))
        cfg.update(dict(settings.get("system_os") or {}))
        self.enabled = bool(cfg.get("enabled", False))
        self.require_approval = bool(cfg.get("require_approval", True))
        self.max_shell_timeout = max(1, min(int(cfg.get("max_shell_timeout", 120) or 120), 600))
        self.audit = SecurityAuditLog(_resolve(str(cfg.get("audit_log", DEFAULTS["audit_log"]))))
        logger.info(
            "System plugin ready: enabled=%s require_approval=%s max_shell_timeout=%d",
            self.enabled,
            self.require_approval,
            self.max_shell_timeout,
        )

    async def teardown(self) -> None:
        self._ctx = None

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec("system.status", "Report system plugin config.", self._tool_status, safety="safe", category="system"),
            ToolSpec("system.info", "OS/CPU/memory/disk summary.", self._tool_info, safety="safe", category="system"),
            ToolSpec("system.processes", "List processes (bounded, filterable).", self._tool_processes, safety="safe", category="system"),
            ToolSpec("system.process", "Detail for one pid.", self._tool_process, safety="safe", category="system"),
            ToolSpec("system.disks", "Disk partitions and usage.", self._tool_disks, safety="safe", category="system"),
            ToolSpec("system.network", "Hostname and local interfaces (no external probe).", self._tool_network, safety="safe", category="system"),
            ToolSpec("system.user", "Current user profile (env names only).", self._tool_user, safety="safe", category="system"),
            ToolSpec("system.apps_installed", "Installed applications inventory.", self._tool_apps_installed, safety="safe", category="system"),
            ToolSpec("system.apps_running", "Running windows/processes.", self._tool_apps_running, safety="safe", category="system"),
            ToolSpec("system.files", "List a well-known user folder (bounded).", self._tool_files, safety="safe", category="system"),
            ToolSpec("system.autostart_get", "Report the per-user login autostart entry.", self._tool_autostart_get, safety="safe", category="system"),
            ToolSpec("system.clipboard_read", "Read clipboard text (sensitive).", self._tool_clipboard_read, safety="caution", category="system"),
            ToolSpec("system.notify", "Show a desktop notification.", self._tool_notify, safety="caution", category="system"),
            ToolSpec("system.open", "Open an http(s) URL or local path.", self._tool_open, safety="caution", category="system"),
            ToolSpec("system.clipboard_write", "Replace clipboard text.", self._tool_clipboard_write, safety="dangerous", category="system"),
            ToolSpec("system.launch", "Launch an executable (argv list, no shell).", self._tool_launch, safety="dangerous", category="system"),
            ToolSpec("system.terminate", "Terminate a process by pid.", self._tool_terminate, safety="dangerous", category="system"),
            ToolSpec("system.shell", "Run an argv command (no shell) with timeout.", self._tool_shell, safety="dangerous", category="system"),
            ToolSpec("system.power", "Sleep/hibernate/shutdown/restart/logoff (dry-run by default).", self._tool_power, safety="dangerous", category="system"),
            ToolSpec("system.autostart_set", "Install the per-user login autostart entry.", self._tool_autostart_set, safety="dangerous", category="system"),
            ToolSpec("system.autostart_remove", "Remove the per-user login autostart entry.", self._tool_autostart_remove, safety="dangerous", category="system"),
        ]

    # ── helpers ─────────────────────────────────────────────────────────

    def _guard(self, action: str, approved: bool) -> Optional[dict[str, Any]]:
        if not self.enabled:
            return {
                "allowed": False,
                "decision": "disabled",
                "reason": "plugin disabled; set enabled: true in configs/plugins.yaml",
                "action": action,
            }
        if self.require_approval and not approved:
            return {
                "allowed": False,
                "decision": "approval_required",
                "reason": f"{action} requires approved=true",
                "action": action,
            }
        return None

    def _block(self, action: str, blocked: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        self._audit(action=action, decision=blocked["decision"], params=params, outcome="blocked", detail=blocked["reason"])
        return blocked

    def _audit(self, *, action: str, decision: str, params: dict[str, Any], outcome: str, detail: Optional[str] = None) -> None:
        if self.audit is None:
            return
        try:
            self.audit.write(
                source=self.name,
                tool=action,
                decision=decision,
                arguments=params,
                outcome=outcome,
                detail=detail,
            )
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

    def _allowed_cwd(self, cwd: Optional[str]) -> Optional[Path]:
        """Resolve a working directory confined to the repo or the user home."""
        roots = [REPO_ROOT.resolve(), Path.home().resolve()]
        target = REPO_ROOT if cwd is None else Path(cwd).expanduser()
        if not target.is_absolute():
            target = REPO_ROOT / target
        resolved = target.resolve()
        if not any(resolved == root or root in resolved.parents for root in roots):
            return None
        return resolved if resolved.is_dir() else None

    @staticmethod
    def _validate_argv(argv: Any) -> Optional[tuple[list[str], str]]:
        if not isinstance(argv, (list, tuple)) or not argv:
            return None, "argv must be a non-empty list"
        values = [str(a) for a in argv]
        if len(values) > 64:
            return None, "argv has too many elements (max 64)"
        if any(len(v) > 4096 for v in values):
            return None, "argv element too long"
        if any("\x00" in v for v in values):
            return None, "argv contains NUL"
        return values, ""

    # ── read-only tools ─────────────────────────────────────────────────

    async def _tool_status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "require_approval": self.require_approval,
            "max_shell_timeout": self.max_shell_timeout,
            "audit_log": None if self.audit is None else str(self.audit.path),
            "psutil_available": system_ops._psutil() is not None,
            "platform": system_ops.platform.system(),
        }

    async def _tool_info(self) -> dict[str, Any]:
        return get_system_info()

    async def _tool_processes(self, limit: int = 50, name: Optional[str] = None, sort: str = "memory") -> dict[str, Any]:
        return list_processes(limit=int(limit or 50), name=name, sort=str(sort or "memory"))

    async def _tool_process(self, pid: int) -> dict[str, Any]:
        return process_detail(int(pid))

    async def _tool_disks(self) -> dict[str, Any]:
        return list_disks()

    async def _tool_network(self) -> dict[str, Any]:
        return network_info()

    async def _tool_user(self) -> dict[str, Any]:
        return user_info()

    async def _tool_apps_installed(self, limit: int = 200) -> dict[str, Any]:
        return installed_apps(limit=int(limit or 200))

    async def _tool_apps_running(self, limit: int = 100) -> dict[str, Any]:
        return running_windows(limit=int(limit or 100))

    async def _tool_files(self, folder: str = "home", query: str = "", limit: int = 50) -> dict[str, Any]:
        return list_user_files(folder=str(folder or "home"), query=str(query or ""), limit=int(limit or 50))

    async def _tool_autostart_get(self) -> dict[str, Any]:
        return system_ops.autostart_get()

    # ── gated tools ─────────────────────────────────────────────────────

    async def _tool_clipboard_read(self, approved: bool = False) -> dict[str, Any]:
        action = "clipboard_read"
        blocked = self._guard(action, approved)
        if blocked is not None:
            return self._block(action, blocked, {})
        result = clipboard_read()
        self._audit(action=action, decision="allowed", params={}, outcome="ok" if result.get("available") else "error", detail=result.get("reason"))
        await self._publish("system.clipboard_read", {"chars": result.get("chars")})
        return {"allowed": True, **result}

    async def _tool_clipboard_write(self, text: str = "", approved: bool = False) -> dict[str, Any]:
        action = "clipboard_write"
        params = {"chars": len(text or "")}
        blocked = self._guard(action, approved)
        if blocked is not None:
            return self._block(action, blocked, params)
        if len(text or "") > MAX_CLIPBOARD_CHARS:
            reason = f"text exceeds {MAX_CLIPBOARD_CHARS} chars"
            self._audit(action=action, decision="invalid", params=params, outcome="blocked", detail=reason)
            return {"allowed": False, "decision": "invalid", "reason": reason, "action": action}
        result = clipboard_write(text or "")
        self._audit(action=action, decision="allowed", params=params, outcome="ok" if result.get("available") else "error", detail=result.get("reason"))
        await self._publish("system.clipboard_write", {"chars": result.get("chars")})
        return {"allowed": True, **result}

    async def _tool_notify(self, title: str = "JARVIS ONE", message: str = "", approved: bool = False) -> dict[str, Any]:
        action = "notify"
        params = {"title": (title or "")[:80], "message_chars": len(message or "")}
        blocked = self._guard(action, approved)
        if blocked is not None:
            return self._block(action, blocked, params)
        result = system_ops.notify(title or "JARVIS ONE", message or "")
        self._audit(action=action, decision="allowed", params=params, outcome="ok" if result.get("available") else "error", detail=result.get("reason"))
        await self._publish("system.notified", {"mechanism": result.get("mechanism")})
        return {"allowed": True, **result}

    async def _tool_open(self, target: str = "", approved: bool = False) -> dict[str, Any]:
        action = "open"
        params: dict[str, Any] = {}
        blocked = self._guard(action, approved)
        if blocked is not None:
            return self._block(action, blocked, params)
        result = open_target(target or "")
        params = {"kind": result.get("kind"), "host": result.get("host")}
        self._audit(action=action, decision="allowed", params=params, outcome="ok" if result.get("available") else "error", detail=result.get("reason"))
        await self._publish("system.opened", params)
        return {"allowed": True, **result}

    async def _tool_launch(self, argv: Any = None, cwd: Optional[str] = None, approved: bool = False) -> dict[str, Any]:
        action = "launch"
        values, error = self._validate_argv(argv)
        params = {"executable": (values or [""])[0], "argc": len(values or [])}
        blocked = self._guard(action, approved)
        if blocked is not None:
            return self._block(action, blocked, params)
        if values is None:
            self._audit(action=action, decision="invalid", params=params, outcome="blocked", detail=error)
            return {"allowed": False, "decision": "invalid", "reason": error, "action": action}
        resolved_cwd = self._allowed_cwd(cwd)
        if resolved_cwd is None:
            reason = "cwd must be an existing directory inside the repo or user home"
            self._audit(action=action, decision="invalid_cwd", params=params, outcome="blocked", detail=reason)
            return {"allowed": False, "decision": "invalid_cwd", "reason": reason, "action": action}
        executable = values[0]
        if "/" in executable or "\\" in executable:
            if not Path(executable).is_file():
                reason = f"executable not found: {executable}"
                self._audit(action=action, decision="not_found", params=params, outcome="blocked", detail=reason)
                return {"allowed": False, "decision": "not_found", "reason": reason, "action": action}
        elif shutil.which(executable) is None:
            reason = f"executable not on PATH: {executable}"
            self._audit(action=action, decision="not_found", params=params, outcome="blocked", detail=reason)
            return {"allowed": False, "decision": "not_found", "reason": reason, "action": action}
        kwargs: dict[str, Any] = {
            "cwd": str(resolved_cwd),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "shell": False,
        }
        if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        try:
            proc = await asyncio.to_thread(self.popen_factory, values, **kwargs)
        except Exception as exc:  # noqa: BLE001
            self._audit(action=action, decision="error", params=params, outcome="error", detail=str(exc))
            return {"allowed": False, "decision": "error", "reason": str(exc), "action": action}
        self._audit(action=action, decision="allowed", params=params, outcome="ok")
        await self._publish("system.launched", {"pid": getattr(proc, "pid", None), **params})
        return {"allowed": True, "ok": True, "pid": getattr(proc, "pid", None), "argv": [values[0], f"<{len(values) - 1} args>"], "cwd": str(resolved_cwd)}

    async def _tool_terminate(self, pid: int = 0, approved: bool = False, force: bool = False) -> dict[str, Any]:
        action = "terminate"
        pid_int = int(pid or 0)
        params = {"pid": pid_int, "force": bool(force)}
        blocked = self._guard(action, approved)
        if blocked is not None:
            return self._block(action, blocked, params)
        if pid_int in CRITICAL_PIDS or pid_int == os.getpid():
            reason = f"refusing to terminate pid {pid_int} (critical or own process)"
            self._audit(action=action, decision="blocked_policy", params=params, outcome="blocked", detail=reason)
            return {"allowed": False, "decision": "blocked_policy", "reason": reason, "action": action}
        started = time.perf_counter()
        result = terminate_process(pid_int, force=bool(force), process_factory=self.process_factory)
        self._audit(
            action=action,
            decision="allowed",
            params={**params, "name": result.get("name")},
            outcome="ok" if result.get("terminated") else "error",
            detail=result.get("reason"),
        )
        await self._publish("system.terminated", {"pid": pid_int, "terminated": result.get("terminated")})
        return {"allowed": True, "duration_ms": round((time.perf_counter() - started) * 1000, 1), **result}

    async def _tool_shell(
        self,
        argv: Any = None,
        approved: bool = False,
        timeout: float = 30,
        cwd: Optional[str] = None,
    ) -> dict[str, Any]:
        action = "shell"
        values, error = self._validate_argv(argv)
        params = {"executable": (values or [""])[0], "argc": len(values or [])}
        blocked = self._guard(action, approved)
        if blocked is not None:
            return self._block(action, blocked, params)
        if values is None:
            self._audit(action=action, decision="invalid", params=params, outcome="blocked", detail=error)
            return {"allowed": False, "decision": "invalid", "reason": error, "action": action}
        resolved_cwd = self._allowed_cwd(cwd)
        if resolved_cwd is None:
            reason = "cwd must be an existing directory inside the repo or user home"
            self._audit(action=action, decision="invalid_cwd", params={**params, "cwd": cwd}, outcome="blocked", detail=reason)
            return {"allowed": False, "decision": "invalid_cwd", "reason": reason, "action": action}
        effective_timeout = max(1, min(float(timeout or 30), float(self.max_shell_timeout)))
        params["cwd"] = str(resolved_cwd)
        params["timeout"] = effective_timeout
        started = time.perf_counter()

        def _run() -> Any:
            return self.run_factory(
                values,
                capture_output=True,
                text=True,
                timeout=effective_timeout,
                cwd=str(resolved_cwd),
                shell=False,
            )

        try:
            completed = await asyncio.to_thread(_run)
        except subprocess.TimeoutExpired:
            self._audit(action=action, decision="allowed", params=params, outcome="error", detail=f"timed out after {effective_timeout}s")
            return {"allowed": True, "ok": False, "timed_out": True, "timeout": effective_timeout, "argv": [values[0], f"<{len(values) - 1} args>"]}
        except Exception as exc:  # noqa: BLE001
            self._audit(action=action, decision="error", params=params, outcome="error", detail=str(exc))
            return {"allowed": False, "decision": "error", "reason": str(exc), "action": action}
        stdout = completed.stdout or ""
        stderr = completed.stderr or ""
        result = {
            "allowed": True,
            "ok": completed.returncode == 0,
            "returncode": completed.returncode,
            "stdout": stdout[:MAX_OUTPUT_CHARS],
            "stderr": stderr[:MAX_OUTPUT_CHARS],
            "stdout_truncated": len(stdout) > MAX_OUTPUT_CHARS,
            "stderr_truncated": len(stderr) > MAX_OUTPUT_CHARS,
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            "argv": [values[0], f"<{len(values) - 1} args>"],
        }
        self._audit(action=action, decision="allowed", params=params, outcome="ok" if result["ok"] else "error", detail=f"returncode={completed.returncode}")
        await self._publish("system.shell", {"returncode": completed.returncode, "executable": values[0]})
        return result

    async def _tool_power(
        self,
        action: str = "",
        approved: bool = False,
        confirm: str = "",
        dry_run: bool = True,
    ) -> dict[str, Any]:
        try:
            plan = power_plan(action or "")
        except ValueError as exc:
            return {"allowed": False, "decision": "invalid", "reason": str(exc), "action": "power"}
        params = {"power_action": plan.get("action")}
        if dry_run:
            self._audit(action="power", decision="dry_run", params=params, outcome="ok")
            return {"allowed": True, "decision": "dry_run", "enabled": self.enabled, **plan}
        blocked = self._guard("power", approved)
        if blocked is not None:
            return self._block("power", blocked, params)
        if (confirm or "") != plan.get("action"):
            reason = f"confirm must equal {plan.get('action')!r}"
            self._audit(action="power", decision="confirm_mismatch", params=params, outcome="blocked", detail=reason)
            return {"allowed": False, "decision": "confirm_mismatch", "reason": reason, "action": "power"}
        result = execute_power(plan["action"] or "", runner=self.run_factory)
        self._audit(action="power", decision="allowed", params=params, outcome="ok" if result.get("ok") else "error", detail=result.get("reason") or result.get("stderr"))
        await self._publish("system.power", {"power_action": plan.get("action"), "ok": result.get("ok")})
        return {"allowed": True, **result}

    async def _tool_autostart_set(self, approved: bool = False) -> dict[str, Any]:
        action = "autostart_set"
        blocked = self._guard(action, approved)
        if blocked is not None:
            return self._block(action, blocked, {})
        result = system_ops.autostart_set()
        self._audit(action=action, decision="allowed", params={"path": result.get("path")}, outcome="ok" if result.get("available") else "error", detail=result.get("reason"))
        await self._publish("system.autostart_set", {"installed": result.get("installed")})
        return {"allowed": True, **result}

    async def _tool_autostart_remove(self, approved: bool = False) -> dict[str, Any]:
        action = "autostart_remove"
        blocked = self._guard(action, approved)
        if blocked is not None:
            return self._block(action, blocked, {})
        result = system_ops.autostart_remove()
        self._audit(action=action, decision="allowed", params={"path": result.get("path")}, outcome="ok" if result.get("available") else "error", detail=result.get("reason"))
        await self._publish("system.autostart_remove", {"removed": result.get("removed")})
        return {"allowed": True, **result}

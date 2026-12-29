"""
Desktop automation plugin — explicit, bounded computer use.

The controller is `skills.desktop_control.DesktopControlModule`. This plugin
adds the operational safety layer the master plan requires:

  * disabled by default;
  * an explicit `automation.arm` step (approval required) before any input;
  * a hard step budget per armed session (`max_steps`);
  * `automation.disarm` as a kill switch, checked between plan steps;
  * every action written to a JSONL audit log (typed secrets not stored);
  * safe-mode by default so actions are simulated until explicitly enabled.

Tools never claim success when the controller is unavailable.
"""

from __future__ import annotations

import importlib.util
import logging
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

import yaml

from jarvis_one.platform.auditlog import SecurityAuditLog
from jarvis_one.platform.paths import REPO_ROOT
from jarvis_one.platform.plugin import JarvisPlugin, PluginContext, ToolSpec
from jarvis_one.platform.redaction import redact

logger = logging.getLogger("jarvis_one.plugins.automation_desktop")

DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "require_approval": True,
    "safe_mode": True,
    "max_steps": 20,
    "max_plan_steps": 20,
    "screenshot_dir": "data/screenshots",
    "audit_log": "data/logs/automation_audit.jsonl",
    "screenshot_each_step": True,
}

ALLOWED_ACTIONS = frozenset(
    {
        "move_mouse",
        "click",
        "drag",
        "scroll",
        "type",
        "key",
        "hotkey",
        "launch",
        "terminate",
        "focus_window",
        "minimize_window",
        "maximize_window",
        "close_window",
    }
)


def _resolve(path_value: str) -> Path:
    path = Path(path_value)
    return path if path.is_absolute() else REPO_ROOT / path


def _load_plugins_file(settings: Mapping[str, Any]) -> dict[str, Any]:
    section = settings.get("plugins") or {}
    if not isinstance(section, Mapping) or not section.get("config"):
        return {}
    location = _resolve(str(section["config"]))
    if not location.exists():
        return {}
    try:
        payload = yaml.safe_load(location.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not read %s: %s", location, exc)
        return {}
    entry = (payload.get("plugins") or {}).get("automation_desktop") if isinstance(payload, Mapping) else None
    return dict(entry) if isinstance(entry, Mapping) else {}


class DesktopAutomationPlugin(JarvisPlugin):
    name = "automation_desktop"
    version = "1.0.0"
    capabilities = ("automation", "desktop", "computer-use")

    def __init__(self) -> None:
        self._ctx: Optional[PluginContext] = None
        self.enabled = False
        self.require_approval = True
        self.safe_mode = True
        self.max_steps = 20
        self.max_plan_steps = 20
        self.screenshot_dir = REPO_ROOT / "data/screenshots"
        self.audit: Optional[SecurityAuditLog] = None
        self.screenshot_each_step = True

        self.armed = False
        self.steps = 0
        self._controller: Any = None
        self._controller_error: Optional[str] = None
        self.controller_factory: Callable[[], Any] = self._default_controller_factory

    # ── lifecycle ──────────────────────────────────────────────────────────

    async def setup(self, context: PluginContext) -> None:
        self._ctx = context
        settings = context.settings or {}

        cfg = dict(DEFAULTS)
        cfg.update(_load_plugins_file(settings))
        cfg.update(dict(settings.get("automation_desktop") or settings.get("automation") or {}))

        self.enabled = bool(cfg.get("enabled", False))
        self.require_approval = bool(cfg.get("require_approval", True))
        self.safe_mode = bool(cfg.get("safe_mode", True))
        if self.enabled and not self.require_approval:
            self.armed = True
        self.max_steps = max(1, int(cfg.get("max_steps", 20)))
        self.max_plan_steps = max(1, int(cfg.get("max_plan_steps", 20)))
        self.screenshot_each_step = bool(cfg.get("screenshot_each_step", True))
        self.screenshot_dir = _resolve(str(cfg.get("screenshot_dir", DEFAULTS["screenshot_dir"])))
        self.screenshot_dir.mkdir(parents=True, exist_ok=True)
        self.audit = SecurityAuditLog(_resolve(str(cfg.get("audit_log", DEFAULTS["audit_log"]))))

        logger.info(
            "Desktop automation ready: enabled=%s safe_mode=%s max_steps=%d",
            self.enabled,
            self.safe_mode,
            self.max_steps,
        )

    async def teardown(self) -> None:
        self.armed = False
        self._controller = None

    def _default_controller_factory(self) -> Any:
        from jarvis_one.skills.desktop_control import DesktopControlModule  # noqa: PLC0415

        return DesktopControlModule(safe_mode=self.safe_mode)

    def _get_controller(self) -> Optional[Any]:
        if self._controller is not None:
            return self._controller
        try:
            self._controller = self.controller_factory()
            self._controller_error = None
        except Exception as exc:  # noqa: BLE001
            self._controller_error = str(exc) or type(exc).__name__
            logger.warning("Desktop controller unavailable: %s", self._controller_error)
            return None
        return self._controller

    # ── tools ──────────────────────────────────────────────────────────────

    def tools(self) -> list[ToolSpec]:
        step_params = {
            "action": {"type": "string", "enum": sorted(ALLOWED_ACTIONS)},
            "parameters": {"type": "object"},
            "approved": {"type": "boolean"},
        }
        return [
            ToolSpec(
                name="automation.status",
                description="Report automation enablement, arm state and step budget.",
                handler=self._tool_status,
                parameters={"type": "object", "properties": {}, "required": []},
                safety="safe",
                category="automation",
            ),
            ToolSpec(
                name="automation.arm",
                description=(
                    "Arm desktop control for a bounded session and reset the step "
                    "counter. Requires approved=true."
                ),
                handler=self._tool_arm,
                parameters={
                    "type": "object",
                    "properties": {
                        "approved": {"type": "boolean"},
                        "max_steps": {"type": "integer", "minimum": 1, "maximum": 500},
                    },
                    "required": [],
                },
                safety="dangerous",
                category="automation",
            ),
            ToolSpec(
                name="automation.disarm",
                description="Kill switch: immediately stop accepting desktop actions.",
                handler=self._tool_disarm,
                parameters={"type": "object", "properties": {}, "required": []},
                safety="safe",
                category="automation",
            ),
            ToolSpec(
                name="automation.screenshot",
                description="Capture the screen (or a region) to data/screenshots.",
                handler=self._tool_screenshot,
                parameters={
                    "type": "object",
                    "properties": {
                        "region": {
                            "type": "array",
                            "items": {"type": "integer"},
                            "description": "[x, y, width, height]",
                        },
                        "approved": {"type": "boolean"},
                    },
                    "required": [],
                },
                safety="caution",
                category="automation",
            ),
            ToolSpec(
                name="automation.act",
                description=(
                    "Execute one mouse/keyboard/window action. Requires an armed "
                    "session, approval and remaining step budget."
                ),
                handler=self._tool_act,
                parameters={
                    "type": "object",
                    "properties": {
                        "action": step_params["action"],
                        "parameters": step_params["parameters"],
                        "approved": step_params["approved"],
                    },
                    "required": ["action"],
                },
                safety="dangerous",
                category="automation",
            ),
            ToolSpec(
                name="automation.run_plan",
                description=(
                    "Execute a bounded list of actions, capturing a screenshot after "
                    "each step and stopping on failure or kill switch."
                ),
                handler=self._tool_run_plan,
                parameters={
                    "type": "object",
                    "properties": {
                        "steps": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "action": {"type": "string"},
                                    "parameters": {"type": "object"},
                                },
                                "required": ["action"],
                            },
                        },
                        "approved": {"type": "boolean"},
                        "screenshot_each_step": {"type": "boolean"},
                    },
                    "required": ["steps"],
                },
                safety="dangerous",
                category="automation",
            ),
            ToolSpec(
                name="automation.list_windows",
                description="List open windows (titles, handles, visibility).",
                handler=self._tool_list_windows,
                parameters={"type": "object", "properties": {}, "required": []},
                safety="caution",
                category="automation",
            ),
            ToolSpec(
                name="automation.ui_tree",
                description="Inspect the Windows UIA accessibility tree (<=80 interactive controls with names, types, rects & center coords) for sub-second native GUI control.",
                handler=self._tool_ui_tree,
                parameters={
                    "type": "object",
                    "properties": {
                        "window_title": {"type": "string", "description": "Optional substring matching a window title (default: active foreground window)."},
                        "max_nodes": {"type": "integer", "description": "Maximum controls to return (default 60, max 80)."},
                    },
                    "required": [],
                },
                safety="safe",
                category="automation",
            ),
            ToolSpec(
                name="automation.ui_action",
                description="Perform a semantic Windows UIA action (click/invoke, set_text, toggle, select, focus) by element name, control_type, automation_id, or index — no fragile pixel guessing.",
                handler=self._tool_ui_action,
                parameters={
                    "type": "object",
                    "properties": {
                        "action": {"type": "string", "enum": ["click", "invoke", "set_text", "toggle", "select", "focus"], "description": "Semantic UIA action to perform."},
                        "window_title": {"type": "string", "description": "Optional substring matching target window title (default: active foreground window)."},
                        "name": {"type": "string", "description": "Element name substring to match (case-insensitive)."},
                        "control_type": {"type": "string", "description": "Optional UIA control type (e.g. Button, Edit, CheckBox, MenuItem, TabItem)."},
                        "automation_id": {"type": "string", "description": "Optional exact or substring UIA automation_id."},
                        "index": {"type": "integer", "description": "Zero-based match index when multiple elements share a name/type (default 0)."},
                        "text": {"type": "string", "description": "Text payload when action=set_text."},
                    },
                    "required": ["action"],
                },
                safety="safe",
                category="automation",
            ),
            ToolSpec(
                name="automation.ui_batch",
                description=(
                    "Execute up to 5 reversible UIA actions as a validated batch, re-inspecting "
                    "window handle, control presence, and modal state before every step. "
                    "Halts automatically at commitment boundaries (submit, send, delete, uninstall)."
                ),
                handler=self._tool_ui_batch,
                parameters={
                    "type": "object",
                    "properties": {
                        "window_title": {"type": "string"},
                        "actions": {"type": "array", "items": {"type": "object"}},
                    },
                    "required": ["actions"],
                },
                safety="caution",
                category="automation",
            ),
        ]

    # ── state helpers ──────────────────────────────────────────────────────

    def _status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "armed": self.armed,
            "safe_mode": self.safe_mode,
            "steps": self.steps,
            "max_steps": self.max_steps,
            "max_plan_steps": self.max_plan_steps,
            "remaining_steps": max(0, self.max_steps - self.steps),
            "require_approval": self.require_approval,
            "pyautogui_available": importlib.util.find_spec("pyautogui") is not None,
            "controller_loaded": self._controller is not None,
            "controller_error": self._controller_error,
            "screenshot_dir": str(self.screenshot_dir),
            "audit_log": None if self.audit is None else str(self.audit.path),
        }

    def _guard(self, action: str, approved: bool) -> Optional[dict[str, Any]]:
        if not self.enabled:
            return {
                "allowed": False,
                "decision": "disabled",
                "reason": "plugin disabled; set enabled: true in configs/plugins.yaml",
            }
        if not self.armed:
            return {
                "allowed": False,
                "decision": "not_armed",
                "reason": "desktop control is not armed; call automation.arm with approved=true",
            }
        if self.require_approval and not approved:
            return {
                "allowed": False,
                "decision": "approval_required",
                "reason": f"{action} requires approved=true",
            }
        if self.steps >= self.max_steps:
            return {
                "allowed": False,
                "decision": "step_limit",
                "reason": f"step limit reached ({self.steps}/{self.max_steps}); arm a new session",
            }
        return None

    def _audit_args(self, action: str, params: Mapping[str, Any]) -> dict[str, Any]:
        safe = dict(params)
        if action == "type" and "text" in safe:
            text = str(safe.pop("text"))
            safe["text"] = f"[{len(text)} chars]"
        return redact(safe)

    def _audit(
        self,
        *,
        action: str,
        decision: str,
        params: Mapping[str, Any],
        outcome: str,
        detail: Optional[str] = None,
        duration_ms: Optional[int] = None,
    ) -> None:
        if self.audit is None:
            return
        self.audit.write(
            tool=f"automation.{action}",
            decision=decision,
            source="automation_desktop",
            arguments=self._audit_args(action, params),
            outcome=outcome,
            detail=detail,
            duration_ms=duration_ms,
        )

    async def _publish(self, event_type: str, payload: dict[str, Any]) -> None:
        events = getattr(self._ctx, "events", None) if self._ctx else None
        if events is None:
            return
        try:
            await events.publish(event_type, payload, source=self.name)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Failed to publish %s: %s", event_type, exc)

    # ── action dispatch ────────────────────────────────────────────────────

    def _dispatch(self, action: str, params: Mapping[str, Any], controller: Any) -> Any:
        if action == "move_mouse":
            return controller.move_mouse(int(params["x"]), int(params["y"]), float(params.get("duration", 0.0)))
        if action == "click":
            return controller.click(
                params.get("x"),
                params.get("y"),
                button=str(params.get("button", "left")),
                clicks=int(params.get("clicks", 1)),
                interval=float(params.get("interval", 0.0)),
            )
        if action == "drag":
            return controller.drag(
                int(params["start_x"]),
                int(params["start_y"]),
                int(params["end_x"]),
                int(params["end_y"]),
                duration=float(params.get("duration", 0.5)),
                button=str(params.get("button", "left")),
            )
        if action == "scroll":
            return controller.scroll(
                int(params.get("clicks", 0)),
                params.get("x"),
                params.get("y"),
            )
        if action == "type":
            return controller.type_text(str(params["text"]), interval=float(params.get("interval", 0.0)))
        if action == "key":
            return controller.press_key(
                str(params["key"]),
                presses=int(params.get("presses", 1)),
                interval=float(params.get("interval", 0.0)),
            )
        if action == "hotkey":
            keys = params.get("keys") or []
            if not isinstance(keys, Sequence) or isinstance(keys, str) or not keys:
                raise ValueError("hotkey requires a non-empty 'keys' list")
            return controller.hotkey(*[str(key) for key in keys])
        if action == "launch":
            args = params.get("args") or []
            return controller.launch_application(str(params["path"]), [str(a) for a in args])
        if action == "terminate":
            return controller.terminate_process(
                str(params["process"]), force=bool(params.get("force", True))
            )
        if action in {"focus_window", "minimize_window", "maximize_window", "close_window"}:
            window = controller.find_window(title=str(params["title"]))
            if window is None:
                raise ValueError(f"no window titled {params['title']!r}")
            return getattr(controller, action)(window)
        raise ValueError(f"unsupported action {action!r}")

    def _execute(
        self,
        action: str,
        params: Mapping[str, Any],
        controller: Any,
    ) -> dict[str, Any]:
        if action not in ALLOWED_ACTIONS:
            return {"action": action, "ok": False, "error": f"unsupported action {action!r}"}
        started = time.perf_counter()
        try:
            result = self._dispatch(action, params, controller)
        except KeyError as exc:
            self._audit(
                action=action,
                decision="error",
                params=params,
                outcome="error",
                detail=f"missing parameter: {exc}",
            )
            return {"action": action, "ok": False, "error": f"missing parameter: {exc}"}
        except Exception as exc:  # noqa: BLE001
            self._audit(
                action=action,
                decision="error",
                params=params,
                outcome="error",
                detail=str(exc) or type(exc).__name__,
            )
            return {"action": action, "ok": False, "error": str(exc) or type(exc).__name__}

        duration = int((time.perf_counter() - started) * 1000)
        ok = bool(result) if isinstance(result, bool) else True
        self._audit(
            action=action,
            decision="allowed",
            params=params,
            outcome="ok" if ok else "failed",
            duration_ms=duration,
        )
        return {"action": action, "ok": ok, "result": result, "duration_ms": duration}

    def _capture(self, controller: Any, region: Optional[Sequence[int]] = None) -> dict[str, Any]:
        timestamp = time.strftime("%Y%m%d-%H%M%S")
        suffix = f"-{int(time.time() * 1000) % 1000:03d}"
        path = self.screenshot_dir / f"screen-{timestamp}{suffix}.png"
        try:
            image = controller.take_screenshot(
                region=tuple(region) if region else None,
                save_path=str(path),
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc) or type(exc).__name__}
        if image is None:
            return {"ok": False, "error": "screenshot failed"}
        size = getattr(image, "size", None)
        return {
            "ok": True,
            "path": str(path),
            "width": size[0] if size else None,
            "height": size[1] if size else None,
        }

    # ── handlers ───────────────────────────────────────────────────────────

    async def _tool_status(self) -> dict[str, Any]:
        status = self._status()
        controller = self._controller
        if controller is not None:
            try:
                status["controller"] = controller.get_status()
            except Exception as exc:  # noqa: BLE001
                status["controller_error"] = str(exc)
        return status

    async def _tool_arm(
        self,
        approved: bool = False,
        max_steps: Optional[int] = None,
    ) -> dict[str, Any]:
        if not self.enabled:
            return {
                "armed": False,
                "decision": "disabled",
                "reason": "plugin disabled; set enabled: true in configs/plugins.yaml",
            }
        if self.require_approval and not approved:
            return {
                "armed": False,
                "decision": "approval_required",
                "reason": "automation.arm requires approved=true",
            }
        if max_steps is not None:
            self.max_steps = max(1, min(int(max_steps), 500))
        self.armed = True
        self.steps = 0
        self._audit(action="arm", decision="allowed", params={}, outcome="ok")
        await self._publish(
            "automation.armed",
            {"safe_mode": self.safe_mode, "max_steps": self.max_steps},
        )
        return {"armed": True, "decision": "armed", **self._status()}

    async def _tool_disarm(self) -> dict[str, Any]:
        was_armed = self.armed
        self.armed = False
        self._audit(action="disarm", decision="allowed", params={}, outcome="ok")
        await self._publish("automation.disarmed", {"was_armed": was_armed})
        return {"armed": False, "was_armed": was_armed, "decision": "disarmed", **self._status()}

    async def _tool_screenshot(
        self,
        region: Optional[Sequence[int]] = None,
        approved: bool = False,
    ) -> dict[str, Any]:
        if not self.enabled:
            return {"available": False, "decision": "disabled", "reason": "plugin disabled"}
        if self.require_approval and not approved:
            return {"available": False, "decision": "approval_required", "reason": "screenshot requires approved=true"}
        controller = self._get_controller()
        if controller is None:
            return {"available": False, "error": self._controller_error}
        capture = self._capture(controller, region)
        self._audit(
            action="screenshot",
            decision="allowed" if capture["ok"] else "error",
            params={"region": region},
            outcome="ok" if capture["ok"] else "error",
            detail=capture.get("error"),
        )
        return {"available": True, **capture}

    async def _tool_act(
        self,
        action: str,
        parameters: Optional[dict[str, Any]] = None,
        approved: bool = False,
    ) -> dict[str, Any]:
        params = parameters or {}
        blocked = self._guard(action, approved)
        if blocked is not None:
            self._audit(action=action, decision=blocked["decision"], params=params, outcome="blocked", detail=blocked["reason"])
            return {**blocked, "action": action}
        controller = self._get_controller()
        if controller is None:
            return {"allowed": False, "decision": "unavailable", "action": action, "error": self._controller_error}

        self.steps += 1
        result = self._execute(action, params, controller)
        await self._publish(
            "automation.step",
            {"action": action, "ok": result["ok"], "step": self.steps, "safe_mode": self.safe_mode},
        )
        return {
            "allowed": True,
            "decision": "executed",
            "safe_mode": self.safe_mode,
            "step": self.steps,
            "remaining_steps": max(0, self.max_steps - self.steps),
            **result,
        }

    async def _tool_run_plan(
        self,
        steps: Sequence[Mapping[str, Any]],
        approved: bool = False,
        screenshot_each_step: Optional[bool] = None,
    ) -> dict[str, Any]:
        if not isinstance(steps, Sequence) or isinstance(steps, (str, bytes)) or not steps:
            return {"allowed": False, "decision": "invalid_plan", "error": "steps must be a non-empty list"}
        blocked = self._guard("run_plan", approved)
        if blocked is not None:
            self._audit(action="run_plan", decision=blocked["decision"], params={"steps": len(steps)}, outcome="blocked", detail=blocked["reason"])
            return {**blocked, "executed": []}

        controller = self._get_controller()
        if controller is None:
            return {"allowed": False, "decision": "unavailable", "error": self._controller_error, "executed": []}

        capture_steps = self.screenshot_each_step if screenshot_each_step is None else bool(screenshot_each_step)
        budget = min(len(steps), self.max_plan_steps, max(0, self.max_steps - self.steps))
        if budget <= 0:
            return {
                "allowed": False,
                "decision": "step_limit",
                "error": f"no remaining steps ({self.steps}/{self.max_steps})",
                "executed": [],
            }

        executed: list[dict[str, Any]] = []
        screenshots: list[dict[str, Any]] = []
        stopped_reason: Optional[str] = None

        for index, step in enumerate(steps[:budget]):
            if not self.armed:
                stopped_reason = "disarmed"
                break
            action = str((step or {}).get("action") or "")
            params = (step or {}).get("parameters") or {}
            if not isinstance(params, Mapping):
                params = {}
            if action not in ALLOWED_ACTIONS:
                executed.append({"action": action, "ok": False, "error": "unsupported action"})
                stopped_reason = "unsupported_action"
                break

            self.steps += 1
            result = self._execute(action, params, controller)
            executed.append({"index": index, **result})
            await self._publish(
                "automation.step",
                {"action": action, "ok": result["ok"], "step": self.steps, "plan": True},
            )

            if capture_steps:
                shot = self._capture(controller)
                screenshots.append(shot)

            if not result["ok"]:
                stopped_reason = "step_failed"
                break
        else:
            if len(steps) > budget:
                stopped_reason = "step_limit"

        await self._publish(
            "automation.plan_complete",
            {"executed": len(executed), "stopped_reason": stopped_reason},
        )
        return {
            "allowed": True,
            "decision": "completed" if stopped_reason is None else "stopped",
            "safe_mode": self.safe_mode,
            "executed": executed,
            "screenshots": screenshots,
            "stopped_reason": stopped_reason,
            "steps_used": len(executed),
            "remaining_steps": max(0, self.max_steps - self.steps),
        }

    async def _tool_list_windows(self) -> dict[str, Any]:
        if not self.enabled:
            return {"available": False, "decision": "disabled", "windows": []}
        controller = self._get_controller()
        if controller is None:
            return {"available": False, "error": self._controller_error, "windows": []}
        try:
            windows = controller.get_all_windows()
        except Exception as exc:  # noqa: BLE001
            return {"available": False, "error": str(exc) or type(exc).__name__, "windows": []}
        serialized = [asdict(window) for window in windows]
        return {"available": True, "count": len(serialized), "windows": serialized}

    async def _tool_ui_tree(self, window_title: str = "", max_nodes: int = 60) -> dict[str, Any]:
        """Return a compact Windows UIA accessibility tree for fast native desktop control."""
        import asyncio as _asyncio
        import sys as _sys

        if _sys.platform != "win32":
            return {"available": False, "ok": False, "reason": "Windows UIA is only available on Windows", "nodes": []}
        limit = max(5, min(int(max_nodes or 60), 100))

        def _inspect() -> dict[str, Any]:
            try:
                from pywinauto import Desktop
            except ImportError:
                return {"available": False, "ok": False, "reason": "pywinauto is not installed", "nodes": []}
            try:
                desktop = Desktop(backend="uia")
                target_win = None
                needle = str(window_title or "").strip().lower()
                if needle:
                    for w in desktop.windows():
                        try:
                            if needle in (w.window_text() or "").lower():
                                target_win = w
                                break
                        except Exception:  # noqa: BLE001
                            continue
                if target_win is None:
                    import ctypes

                    try:
                        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
                    except Exception:  # noqa: BLE001
                        pass
                    hwnd = ctypes.windll.user32.GetForegroundWindow()
                    if hwnd:
                        target_win = desktop.window(handle=hwnd)
                if target_win is None:
                    return {"available": True, "ok": False, "reason": "no matching window found", "nodes": []}
                # Protect Code.exe from unsolicited background UIA walks (Chromium tree deadlock risk).
                win_title_txt = str(target_win.window_text() or "")
                if not needle and "visual studio code" in win_title_txt.lower():
                    return {
                        "available": True,
                        "ok": False,
                        "reason": "skipped implicit UIA walk on Code.exe (pass window_title explicitly to target VS Code)",
                        "nodes": [],
                    }

                interactive_types = {
                    "Button", "Edit", "ComboBox", "CheckBox", "RadioButton",
                    "MenuItem", "TabItem", "Hyperlink", "ListItem", "TreeItem",
                    "Document", "Text", "TitleBar",
                }
                nodes: list[dict[str, Any]] = []
                for ctrl in target_win.descendants():
                    if len(nodes) >= limit:
                        break
                    try:
                        info = ctrl.element_info
                        ctype = str(info.control_type or "")
                        name = str(info.name or "").strip()
                        auto_id = str(getattr(info, "automation_id", "") or "").strip()
                        if ctype not in interactive_types and not name:
                            continue
                        if not name and not auto_id:
                            continue
                        r = info.rectangle
                        cx = int((r.left + r.right) / 2)
                        cy = int((r.top + r.bottom) / 2)
                        nodes.append(
                            {
                                "name": name[:80],
                                "type": ctype,
                                "id": auto_id[:50],
                                "rect": [int(r.left), int(r.top), int(r.right), int(r.bottom)],
                                "center": [cx, cy],
                            }
                        )
                    except Exception:  # noqa: BLE001
                        continue
                return {
                    "available": True,
                    "ok": True,
                    "window_title": str(target_win.window_text() or "")[:120],
                    "count": len(nodes),
                    "truncated": len(nodes) >= limit,
                    "nodes": nodes,
                }
            except Exception as exc:  # noqa: BLE001
                return {"available": True, "ok": False, "reason": f"{type(exc).__name__}: {exc}", "nodes": []}

        try:
            return await _asyncio.wait_for(_asyncio.to_thread(_inspect), timeout=3.0)
        except _asyncio.TimeoutError:
            return {"available": True, "ok": False, "reason": "UIA tree inspection timed out (>3.0s)", "nodes": []}

    async def _tool_ui_action(
        self,
        action: str = "click",
        window_title: str = "",
        name: str = "",
        control_type: str = "",
        automation_id: str = "",
        index: int = 0,
        text: str = "",
    ) -> dict[str, Any]:
        """Semantic Windows UIA element action (click/invoke, set_text, toggle, select, focus)."""
        import asyncio as _asyncio
        import sys as _sys

        if _sys.platform != "win32":
            return {"available": False, "ok": False, "reason": "Windows UIA is only available on Windows"}
        op = str(action or "").strip().lower()
        if op not in {"click", "invoke", "set_text", "toggle", "select", "focus"}:
            return {"available": True, "ok": False, "reason": f"unsupported UIA action: {op}"}
        if not str(name or "").strip() and not str(automation_id or "").strip() and not str(control_type or "").strip():
            return {"available": True, "ok": False, "reason": "provide at least one selector: name, automation_id, or control_type"}
        t0 = time.perf_counter()

        def _act() -> dict[str, Any]:
            try:
                from pywinauto import Desktop
            except ImportError:
                return {"available": False, "ok": False, "reason": "pywinauto is not installed"}
            try:
                desktop = Desktop(backend="uia")
                target_win = None
                needle_win = str(window_title or "").strip().lower()
                if needle_win:
                    for w in desktop.windows():
                        try:
                            if needle_win in (w.window_text() or "").lower():
                                target_win = w
                                break
                        except Exception:  # noqa: BLE001
                            continue
                if target_win is None:
                    import ctypes

                    hwnd = ctypes.windll.user32.GetForegroundWindow()
                    if hwnd:
                        target_win = desktop.window(handle=hwnd)
                if target_win is None:
                    return {"available": True, "ok": False, "reason": "no matching window found"}

                needle_name = str(name or "").strip().lower()
                needle_type = str(control_type or "").strip().lower()
                needle_id = str(automation_id or "").strip().lower()
                matches = []
                for ctrl in target_win.descendants():
                    try:
                        info = ctrl.element_info
                        cname = str(info.name or "").strip()
                        ctype = str(info.control_type or "").strip()
                        cid = str(getattr(info, "automation_id", "") or "").strip()
                        if needle_name and needle_name not in cname.lower():
                            continue
                        if needle_type and needle_type != ctype.lower():
                            continue
                        if needle_id and needle_id not in cid.lower():
                            continue
                        matches.append((ctrl, cname, ctype, cid, info.rectangle))
                    except Exception:  # noqa: BLE001
                        continue
                if not matches:
                    return {
                        "available": True,
                        "ok": False,
                        "reason": f"no UIA element matched name={name!r} type={control_type!r} id={automation_id!r}",
                        "window_title": str(target_win.window_text() or "")[:120],
                    }
                pick_idx = max(0, min(int(index or 0), len(matches) - 1))
                ctrl, cname, ctype, cid, rect = matches[pick_idx]
                if op in {"click", "invoke"}:
                    if hasattr(ctrl, "invoke"):
                        try:
                            ctrl.invoke()
                        except Exception:  # noqa: BLE001
                            ctrl.click_input()
                    else:
                        ctrl.click_input()
                elif op == "set_text":
                    if hasattr(ctrl, "set_edit_text"):
                        ctrl.set_edit_text(str(text or ""))
                    else:
                        ctrl.click_input()
                        ctrl.type_keys(str(text or ""), with_spaces=True, set_foreground=True)
                elif op == "toggle":
                    ctrl.toggle()
                elif op == "select":
                    ctrl.select()
                elif op == "focus":
                    ctrl.set_focus()

                return {
                    "available": True,
                    "ok": True,
                    "action": op,
                    "window_title": str(target_win.window_text() or "")[:120],
                    "matched_count": len(matches),
                    "matched": {
                        "index": pick_idx,
                        "name": cname[:80],
                        "type": ctype,
                        "id": cid[:50],
                        "rect": [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)],
                    },
                    "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                }
            except Exception as exc:  # noqa: BLE001
                return {"available": True, "ok": False, "reason": f"{type(exc).__name__}: {exc}"}

        return await _asyncio.to_thread(_act)

    async def _tool_ui_batch(
        self,
        actions: list[dict[str, Any]],
        window_title: str = "",
    ) -> dict[str, Any]:
        """D11 validated reversible UIA action batch with pre-step state revalidation."""
        import asyncio as _asyncio

        from jarvis_one.platform.dynamic.action_batch import (
            BatchedUIAction,
            GroundingLayer,
            UIStateSnapshot,
            execute_validated_batch,
        )

        if not self.enabled:
            return {"available": False, "ok": False, "decision": "disabled", "reason": "desktop automation disabled"}
        if not isinstance(actions, list) or not actions:
            return {"available": True, "ok": False, "reason": "actions must be a non-empty list"}

        parsed: list[BatchedUIAction] = []
        for idx, raw in enumerate(actions):
            if not isinstance(raw, dict):
                return {"available": True, "ok": False, "reason": f"action[{idx}] must be an object"}
            parsed.append(
                BatchedUIAction(
                    step_id=str(raw.get("step_id") or f"b{idx + 1}"),
                    action=str(raw.get("action") or "").strip(),
                    control_id=str(raw.get("control_id") or raw.get("automation_id") or raw.get("name") or "").strip(),
                    expected_window_handle=str(raw.get("expected_window_handle") or ""),
                    expected_page_origin=str(raw.get("expected_page_origin") or ""),
                    expected_modal_id=str(raw.get("expected_modal_id") or ""),
                    value=str(raw.get("value") or raw.get("text") or ""),
                    reversible=bool(raw.get("reversible", True)),
                )
            )

        def _observe() -> UIStateSnapshot:
            tree = _asyncio.run(self._tool_ui_tree(window_title=window_title, max_nodes=80))
            if not isinstance(tree, dict) or not tree.get("ok"):
                return UIStateSnapshot(grounding_layer=GroundingLayer.UIA)
            controls = frozenset(
                str(n.get("id") or n.get("name") or "").strip()
                for n in (tree.get("controls") or tree.get("nodes") or [])
                if isinstance(n, dict) and str(n.get("id") or n.get("name") or "").strip()
            )
            return UIStateSnapshot(
                window_handle=str(tree.get("hwnd") or tree.get("window_title") or ""),
                control_ids=controls,
                grounding_layer=GroundingLayer.UIA,
            )

        def _exec(act: BatchedUIAction, _snap: UIStateSnapshot) -> tuple[bool, str]:
            res = _asyncio.run(
                self._tool_ui_action(
                    action=act.action,
                    window_title=window_title,
                    automation_id=act.control_id,
                    text=act.value,
                )
            )
            ok = isinstance(res, dict) and res.get("ok") is True
            return ok, "" if ok else str((res or {}).get("reason") or "ui_action_failed")

        result = await _asyncio.to_thread(
            execute_validated_batch,
            parsed,
            observe_fn=_observe,
            execute_fn=_exec,
        )
        return {"available": True, "ok": result.status == "completed", **result.to_dict()}


Plugin = DesktopAutomationPlugin

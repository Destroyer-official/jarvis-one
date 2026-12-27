"""Hybrid GUI-API Priority & NDJSON Action-Block Streaming Executor (Phase C).

Design:
  * Byte-identical `STATIC_SYSTEM_PROMPT` at token 0 so llama-server `-cram` KV prefix
    cache hits on every turn.
  * Streams 1–4 ordered NDJSON action lines per turn via SSE from local `llama-swap`
    (`http://127.0.0.1:8080/v1/chat/completions`, default `gguf-local` thinking OFF;
    `gguf-lfm` for simple bursts).
  * Executes each NDJSON line immediately when `\\n` completes while later lines are
    still decoding.
  * Checks monotonic timestamp freshness, live foreground window identity, and
    `AbortEvent` before firing every queued line; flushes remaining lines on mismatch.
  * Hybrid GUI-API Priority (UFO^2 pattern): prefers OS-native APIs (`AppResolver`,
    Win32 focus, UIA `InvokePattern`/`ValuePattern`, clipboard) before physical
    `SendInput` cursor actuation.
  * Enforces synchronous delete-only `[y/N]` confirmation via `check_delete_guard` +
    blocks destructive hotkeys (`shift+delete`) without explicit confirmation.
"""

from __future__ import annotations

import ast
import ctypes
import hashlib
import json
import logging
import math
import os
import queue
import re
import subprocess
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from typing import Any, Optional

import httpx

logger = logging.getLogger("jarvis_one.desktop.stream_executor")

from jarvis_one.platform.app_resolver import ResolvedApp, get_app_resolver
from jarvis_one.platform.warm_workers import check_delete_guard

from .instant_grammar import InstantDesktopGrammar
from .live_vision_bus import LiveVisionBus
from .micro_decider import MicroDecider
from .preflight import PreflightGate
from .privacy_guard import PrivacyBlinder, get_foreground_window_info, wrap_untrusted_screen_data
from .risk_gate import assess_pre_action_risk, run_cancellable_countdown
from .screen_overlay import ScreenOverlay, parse_overlay_style
from .six_clocks import SixClockProfiler, SixClockRecord
from .uia_delta import PLANNER_MAX_ITEMS, UIAControl, UIADeltaTracker, UIASnapshot
from .vision_grounder import GroundCascade
from .win32_actuation import (
    AbortError,
    ControlState,
    HumanInterruptHook,
    InputDispatchError,
    PausedError,
    Win32Actuator,
    check_uipi_target,
    get_virtual_screen_bounds,
)

IS_WINDOWS = os.name == "nt"


def _get_foreground_hwnd() -> int:
    if not IS_WINDOWS:
        return 0
    get_foreground = ctypes.windll.user32.GetForegroundWindow
    get_foreground.argtypes = []
    get_foreground.restype = ctypes.c_void_p
    return int(get_foreground() or 0)


def _same_foreground_target(
    start_hwnd: int,
    current_hwnd: int,
    start_title: str,
    current_title: str,
    start_process: str,
    current_process: str,
) -> bool:
    if start_hwnd and current_hwnd == start_hwnd:
        return True
    process = os.path.basename(str(start_process or "")).casefold()
    return bool(
        process == "applicationframehost.exe"
        and os.path.basename(str(current_process or "")).casefold() == process
        and str(start_title or "").strip().casefold()
        and str(start_title).strip().casefold() == str(current_title or "").strip().casefold()
    )


def _is_window_alive(hwnd: int) -> bool:
    if not IS_WINDOWS or not hwnd:
        return bool(hwnd)
    try:
        import win32gui  # noqa: PLC0415

        return bool(win32gui.IsWindow(int(hwnd)))
    except Exception:  # noqa: BLE001
        return False



from .stream_executor_parts.action_dispatch import dispatch_action as _dispatch_action
from .stream_executor_parts.action_validation import (
    ActionExecutionRecord,
    StreamRunResult,
    _control_confirms_numeric_result,
    _evaluate_arithmetic_expression,
    _expected_arithmetic_result,
    _extract_arithmetic_expression,
    _extract_numeric_result_claim,
    _iter_ndjson_from_text_chunks,
    _match_uia_control,
    _parse_action_payload,
    _parse_native_tool_call,
    _snapshot_confirms_numeric_result,
    _snapshot_has_editable_control,
    _validate_stream_action,
    parse_ndjson_line,
)
from .stream_executor_parts.fsm_compiler import (
    auto_compile_verified_run as _auto_compile_verified_run_impl,
)
from .stream_executor_parts.prompts_and_schemas import (
    ACTION_SPEED_PROFILES,
    DEFAULT_LLAMA_SWAP_URL,
    DEFAULT_MODEL,
    EXECUTION_MODES,
    FAST_BURST_MODEL,
    MODEL_SPEED_PROFILES,
    STATIC_SYSTEM_PROMPT,
    SUPPORTED_VERBS,
    _ACTION_FIELDS,
    _ARITHMETIC_EXPRESSION_RE,
    _DESKTOP_ACTION_RESPONSE_FORMAT,
    _FENCE_RE,
    _FUNCTION_CALL_RE,
    _GUIDED_REFERENCE_RE,
    _INVOKABLE_CONTROL_TYPES,
    _NUMERIC_RESULT_CONTEXT_RE,
    _NUMERIC_RESULT_LABEL_RE,
    _NUMERIC_TOKEN_RE,
    _PARAMETER_RE,
    _POST_ACTION_OBSERVATION_VERBS,
    _REQUIRED_ACTION_FIELDS,
    _TOOL_CALL_RE,
    _UWP_LAUNCH_READY_POLL_S,
    _UWP_LAUNCH_READY_TIMEOUT_S,
)
from .stream_executor_parts.safety_guards import (
    _is_delete_hotkey,
    _is_sas_hotkey,
    _needs_delete_confirm,
)


def launch_resolved_app(resolved: ResolvedApp) -> dict[str, Any]:
    """Launch a resolved Windows app via OS-native API (no cursor/Start Menu clicking)."""
    if not IS_WINDOWS:
        return {"ok": False, "error": "non_windows"}
    target = resolved.target
    if resolved.kind == "uwp":
        uwp_uri = target if target.lower().startswith("shell:") else f"shell:AppsFolder\\{target}"
        subprocess.Popen(["explorer.exe", uwp_uri], close_fds=True)
        target = uwp_uri
    elif resolved.kind == "lnk":
        os.startfile(target)  # type: ignore[attr-defined]
    else:
        subprocess.Popen([target], close_fds=True)

    window = focus_window_native(title=resolved.name, wait_ms=2500)
    if not window.get("ok"):
        return {
            "ok": False,
            "error": "app_window_not_ready",
            "app": resolved.name,
            "kind": resolved.kind,
            "target": target,
            "detail": window,
        }
    return {
        "ok": True,
        "app": resolved.name,
        "kind": resolved.kind,
        "target": target,
        "hwnd": window.get("hwnd"),
        "title": window.get("title", ""),
    }


def focus_window_native(*, title: str = "", process: str = "", hwnd: Optional[int] = None, wait_ms: int = 2500) -> dict[str, Any]:
    """Focus a matching top-level visible window via Win32 API (polls briefly for cold UWP launches)."""
    if not IS_WINDOWS:
        return {"ok": False, "error": "non_windows"}
    import ctypes  # noqa: PLC0415
    import win32con  # noqa: PLC0415
    import win32gui  # noqa: PLC0415
    import win32process  # noqa: PLC0415

    target_hwnd = int(hwnd or 0)
    t_needle = str(title or "").strip().lower()
    p_needle = str(process or "").strip().lower()

    if not target_hwnd:
        deadline = time.monotonic() + max(0.0, float(wait_ms) / 1000.0)
        matches: list[tuple[int, str]] = []
        while True:
            matches.clear()

            def _enum(h: int, _extra: Any) -> bool:
                if not win32gui.IsWindowVisible(h):
                    return True
                wt = str(win32gui.GetWindowText(h) or "")
                if not wt:
                    return True
                if t_needle and t_needle not in wt.lower():
                    return True
                if p_needle:
                    try:
                        _, pid = win32process.GetWindowThreadProcessId(h)
                        h_proc = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
                        pname = ""
                        if h_proc:
                            try:
                                buf = ctypes.create_unicode_buffer(512)
                                sz = ctypes.c_ulong(len(buf))
                                if ctypes.windll.kernel32.QueryFullProcessImageNameW(h_proc, 0, buf, ctypes.byref(sz)):
                                    pname = os.path.basename(buf.value).lower()
                            finally:
                                ctypes.windll.kernel32.CloseHandle(h_proc)
                        if p_needle not in pname:
                            return True
                    except Exception:  # noqa: BLE001
                        return True
                matches.append((int(h), wt))
                return True

            win32gui.EnumWindows(_enum, None)
            if matches or time.monotonic() >= deadline:
                break
            time.sleep(0.1)
        if not matches:
            return {"ok": False, "error": f"no_window_matching(title={title!r}, process={process!r})"}
        target_hwnd = matches[0][0]

    try:
        if win32gui.IsIconic(target_hwnd):
            win32gui.ShowWindow(target_hwnd, win32con.SW_RESTORE)
        # Allow foreground switch even from background worker threads
        fg_hwnd = win32gui.GetForegroundWindow()
        try:
            allow_foreground = ctypes.windll.user32.AllowSetForegroundWindow
            allow_foreground.argtypes = [ctypes.c_ulong]
            allow_foreground.restype = ctypes.c_int
            allow_foreground(0xFFFFFFFF)
        except Exception:  # noqa: BLE001
            pass
        cur_tid = ctypes.windll.kernel32.GetCurrentThreadId()
        fg_tid = ctypes.windll.user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
        attached = False
        if fg_tid and fg_tid != cur_tid:
            attached = bool(ctypes.windll.user32.AttachThreadInput(cur_tid, fg_tid, True))
        try:
            win32gui.BringWindowToTop(target_hwnd)
            win32gui.SetForegroundWindow(target_hwnd)
        finally:
            if attached:
                ctypes.windll.user32.AttachThreadInput(cur_tid, fg_tid, False)
        deadline = time.monotonic() + 0.5
        while win32gui.GetForegroundWindow() != target_hwnd and time.monotonic() < deadline:
            time.sleep(0.01)
        if win32gui.GetForegroundWindow() != target_hwnd:
            return {"ok": False, "error": "foreground_activation_failed", "hwnd": target_hwnd}
        return {"ok": True, "hwnd": target_hwnd, "title": str(win32gui.GetWindowText(target_hwnd) or "")}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"focus_failed:{exc}"}


def read_clipboard_text() -> str:
    if not IS_WINDOWS:
        return ""
    import win32clipboard  # noqa: PLC0415
    import win32con  # noqa: PLC0415

    for _ in range(5):
        try:
            win32clipboard.OpenClipboard()
            try:
                if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                    return str(win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT) or "")
                return ""
            finally:
                win32clipboard.CloseClipboard()
        except Exception:  # noqa: BLE001
            time.sleep(0.015)
    return ""



class HyperdriveStreamExecutor:
    """Streams NDJSON action blocks from local llama-swap with Hybrid GUI-API Priority."""

    def __init__(
        self,
        *,
        endpoint: str = DEFAULT_LLAMA_SWAP_URL,
        model: str = DEFAULT_MODEL,
        actuator: Optional[Win32Actuator] = None,
        interrupt_hook: Optional[HumanInterruptHook] = None,
        uia: Optional[UIADeltaTracker] = None,
        vision_bus: Optional[LiveVisionBus] = None,
        overlay: Optional[ScreenOverlay] = None,
        unattended: bool = False,
        privacy_blinder: Optional[PrivacyBlinder] = None,
        confirm_fn: Optional[Callable[[str], bool]] = None,
        max_queue_age_ms: float = 2500.0,
        action_speed: str = "balanced",
        model_speed: str = "balanced",
        keep_focus: bool = True,
        mode: str = "background",
        only_app: str = "",
        clock_profiler: Optional[SixClockProfiler] = None,
        undo_journal: Any = None,
        critic: Any = None,
        barrier_recovery: Any = None,
        measure_app_response: bool = False,
        stream_fn: Optional[Callable[[list[dict[str, str]], str], tuple[Iterator[str], dict[str, int]]]] = None,
        require_post_action_observation: bool = True,
    ) -> None:
        self.endpoint = endpoint
        self.model = model
        self.privacy_blinder = privacy_blinder or PrivacyBlinder(only_app=only_app)
        self.unattended = bool(unattended)
        self.interrupt_hook = (
            None
            if self.unattended and interrupt_hook is None
            else (
                interrupt_hook
                or getattr(actuator, "interrupt_hook", None)
                or HumanInterruptHook()
            )
        )
        self.actuator = actuator or Win32Actuator(interrupt_hook=self.interrupt_hook)
        if getattr(self.actuator, "interrupt_hook", None) is None:
            self.actuator.interrupt_hook = self.interrupt_hook
        self.uia = uia or UIADeltaTracker(privacy_blinder=self.privacy_blinder)
        self.vision_bus = vision_bus
        self.overlay = overlay
        self.confirm_fn = confirm_fn  # None => fail-closed on delete confirmations
        self.max_queue_age_ms = max(250.0, float(max_queue_age_ms))
        self.keep_focus = bool(keep_focus)
        self.mode = mode if mode in EXECUTION_MODES else "background"
        self.only_app = str(only_app or "")
        self.clock_profiler = clock_profiler
        self.undo_journal = undo_journal
        self.critic = critic
        self.barrier_recovery = barrier_recovery
        self.measure_app_response = bool(measure_app_response)
        self.require_post_action_observation = bool(require_post_action_observation)
        self.active_run_id: str = ""
        self.active_goal: str = ""
        self.grammar = InstantDesktopGrammar()
        self.dry_run_log: list[dict[str, Any]] = []
        self._stream_fn = stream_fn
        self._app_resolver = get_app_resolver()
        # Live mid-task steering queue (never kills session on redirect!)
        self.steer_queue: "queue.Queue[str]" = queue.Queue()
        self.action_speed = "balanced"
        self.model_speed = "balanced"
        self.step_gap_ms = 60
        self.enable_thinking = False
        self._last_guided_target: Optional[dict[str, Any]] = None
        self.preflight = PreflightGate()
        self.micro_decider = MicroDecider()
        self.ground_cascade = GroundCascade()
        self.set_action_speed(action_speed)
        self.set_model_speed(model_speed)

    def set_mode(self, mode: str) -> str:
        m = str(mode or "background").strip().lower()
        self.mode = m if m in EXECUTION_MODES else "background"
        if self.overlay is not None:
            comp_map = {"dry_run": "dry_run", "guide": "guide", "background": "working", "drive": "working"}
            self.overlay.set_mode("teach" if self.mode == "guide" else "execution")
            self.overlay.set_companion(comp_map.get(self.mode, "idle"))
        return self.mode

    def set_action_speed(self, profile: str) -> dict[str, int]:
        """Set Action Speed independently of Model Speed: deliberate | balanced | fast."""
        key = str(profile or "balanced").strip().lower()
        cfg = ACTION_SPEED_PROFILES.get(key) or ACTION_SPEED_PROFILES["balanced"]
        self.action_speed = key if key in ACTION_SPEED_PROFILES else "balanced"
        self.actuator.glide_default_ms = int(cfg["glide_ms"])
        self.step_gap_ms = int(cfg["step_gap_ms"])
        return {"glide_ms": self.actuator.glide_default_ms, "step_gap_ms": self.step_gap_ms}

    def set_model_speed(self, profile: str) -> dict[str, Any]:
        """Set Model Speed independently of Action Speed: fast_burst | balanced | deep."""
        key = str(profile or "balanced").strip().lower()
        cfg = MODEL_SPEED_PROFILES.get(key) or MODEL_SPEED_PROFILES["balanced"]
        self.model_speed = key if key in MODEL_SPEED_PROFILES else "balanced"
        self.model = str(cfg["model"])
        self.enable_thinking = bool(cfg["enable_thinking"])
        return {"model": self.model, "enable_thinking": self.enable_thinking}

    def _recover_passive_foreground_drift(self, target_hwnd: int) -> dict[str, Any]:
        hook = self.interrupt_hook
        if not self.unattended and (hook is None or not bool(getattr(hook, "is_running", False))):
            return {"ok": False, "error": "human_input_monitor_unavailable"}
        if (
            bool(getattr(hook, "is_paused", False))
            or bool(getattr(hook, "is_hard_stopped", False))
            or bool(getattr(getattr(hook, "abort_event", None), "is_set", lambda: False)())
        ):
            return {"ok": False, "error": "human_input_detected"}

        focused = focus_window_native(hwnd=target_hwnd, wait_ms=500)
        if not focused.get("ok"):
            return {
                "ok": False,
                "error": "passive_refocus_failed",
                "detail": focused.get("error", ""),
            }
        if (
            bool(getattr(hook, "is_paused", False))
            or bool(getattr(hook, "is_hard_stopped", False))
            or bool(getattr(getattr(hook, "abort_event", None), "is_set", lambda: False)())
        ):
            return {"ok": False, "error": "human_input_detected"}
        if _get_foreground_hwnd() != target_hwnd:
            return {"ok": False, "error": "passive_refocus_verification_failed"}
        return {"ok": True, "hwnd": target_hwnd}

    def steer(self, instruction: str) -> bool:
        """Push a live mid-task redirect onto steer_queue without terminating the run."""
        text = str(instruction or "").strip()
        if not text:
            return False
        self.steer_queue.put(text)
        return True

    def _drain_steer(self) -> list[str]:
        out: list[str] = []
        while True:
            try:
                out.append(self.steer_queue.get_nowait())
            except queue.Empty:
                break
        return out

    @property
    def last_guided_target(self) -> Optional[dict[str, Any]]:
        return self._last_guided_target

    def _resolve_color_pair(self, action: dict[str, Any]) -> tuple[Optional[tuple[int, int, int]], Optional[tuple[int, int, int]]]:
        style_text = str(action.get("style") or "")
        fg_raw = action.get("fg_color") or action.get("color")
        bg_raw = action.get("bg_color")
        if style_text:
            return parse_overlay_style(style_text)
        fg = tuple(int(c) for c in fg_raw) if isinstance(fg_raw, (list, tuple)) and len(fg_raw) == 3 else (
            parse_overlay_style(str(fg_raw))[0] if isinstance(fg_raw, str) else None
        )
        bg = tuple(int(c) for c in bg_raw) if isinstance(bg_raw, (list, tuple)) and len(bg_raw) == 3 else (
            parse_overlay_style(str(bg_raw))[0] if isinstance(bg_raw, str) else None
        )
        return fg, bg  # type: ignore[return-value]

    def _stream_sse_llama_swap(
        self,
        messages: list[dict[str, str]],
        model: str,
        *,
        stats_out: dict[str, int],
        max_tokens: int = 192,
    ) -> Iterator[str]:
        """Stream SSE content tokens directly from local llama-swap (:8080) with cache_prompt=True."""
        payload = {
            "model": model,
            "messages": messages,
            "stream": True,
            "temperature": 0.0,
            "max_tokens": int(max_tokens),
            "cache_prompt": True,
            "chat_template_kwargs": {"enable_thinking": bool(self.enable_thinking)},
            "stream_options": {"include_usage": True},
            "response_format": _DESKTOP_ACTION_RESPONSE_FORMAT,
        }
        with httpx.Client(timeout=httpx.Timeout(60.0, connect=5.0)) as client:
            with client.stream("POST", self.endpoint, json=payload) as resp:
                resp.raise_for_status()
                for raw_line in resp.iter_lines():
                    if self.actuator.abort_event.is_set():
                        return
                    line = str(raw_line or "").strip()
                    if not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue
                    # Capture llama.cpp `-cram` KV prefix cache metrics when emitted
                    timings = chunk.get("timings")
                    if isinstance(timings, dict):
                        stats_out["cache_n"] = int(timings.get("cache_n") or stats_out.get("cache_n", 0))
                        stats_out["prompt_n"] = int(timings.get("prompt_n") or stats_out.get("prompt_n", 0))
                    usage = chunk.get("usage")
                    if isinstance(usage, dict):
                        ptd = usage.get("prompt_tokens_details") or {}
                        if isinstance(ptd, dict) and ptd.get("cached_tokens") is not None:
                            stats_out["cache_n"] = max(stats_out.get("cache_n", 0), int(ptd["cached_tokens"]))
                        if usage.get("prompt_tokens") is not None:
                            stats_out["prompt_n"] = max(
                                stats_out.get("prompt_n", 0),
                                int(usage["prompt_tokens"]) - int(stats_out.get("cache_n", 0)),
                            )
                    choices = chunk.get("choices") or []
                    if choices and isinstance(choices[0], dict):
                        delta = choices[0].get("delta") or {}
                        content = delta.get("content")
                        if content:
                            yield str(content)

    def _build_messages(self, goal: str, history: list[str], delta_text: str) -> list[dict[str, str]]:
        # Token 0 MUST remain byte-identical across every turn for `-cram` KV prefix caching.
        user_parts = [f"Goal: {goal}"]
        if history:
            user_parts.append("Recent executed:\n" + "\n".join(history[-6:]))
        if delta_text:
            user_parts.append(f"Screen:\n{delta_text}")
        return [
            {"role": "system", "content": STATIC_SYSTEM_PROMPT},
            {"role": "user", "content": "\n\n".join(user_parts)},
        ]

    def _guided_target_context(self, goal: str, snap: UIASnapshot) -> str:
        target = self._last_guided_target
        if not target or not _GUIDED_REFERENCE_RE.search(goal):
            return ""

        target_hwnd = int(target.get("hwnd") or 0)
        target_process = str(target.get("process_name") or "").casefold()
        if (
            snap.blocked
            or snap.skipped_reason
            or not target_hwnd
            or snap.hwnd != target_hwnd
            or snap.process_name.casefold() != target_process
        ):
            return "The previous guide target is not confirmed in the current window; do not use stale target coordinates."

        target_id = str(target.get("automation_id") or "").casefold()
        target_name = str(target.get("name") or "").casefold()
        matches = [
            control
            for control in snap.controls
            if (target_id and control.automation_id.casefold() == target_id)
            or (not target_id and target_name and control.name.casefold() == target_name)
        ]
        if len(matches) != 1:
            return "The previous guide target is not uniquely present in the current screen; do not use stale target coordinates."

        control = matches[0]
        evidence = json.dumps(
            {
                "name": control.name,
                "automation_id": control.automation_id,
                "control_type": control.control_type,
                "center_norm": control.center_norm,
            },
            ensure_ascii=False,
        )
        return (
            "Previously guided target, re-confirmed in the current UIA screen:\n"
            + wrap_untrusted_screen_data(evidence, source=f"uia:{snap.process_name or 'guided_target'}")
        )

    def _wait_for_uwp_interactive_control(
        self, launch_result: dict[str, Any], app_name: str
    ) -> dict[str, Any]:
        hwnd = int(launch_result.get("hwnd") or 0)
        if not hwnd:
            return {
                **launch_result,
                "ok": False,
                "error": "app_uia_not_ready",
                "detail": "UWP launch returned no focused window handle",
            }

        started_at = time.monotonic()
        deadline = started_at + _UWP_LAUNCH_READY_TIMEOUT_S
        last_snapshot: Optional[UIASnapshot] = None
        ready_types = {"button", "edit", "text", "combobox", "tabitem"}
        invalidate = getattr(self.uia, "invalidate_cache", None)
        while True:
            if callable(invalidate):
                invalidate(hwnd)
            snapshot = self.uia.snapshot_foreground(hwnd=hwnd, app=app_name)
            last_snapshot = snapshot
            ready_controls = [
                control
                for control in snapshot.controls
                if snapshot.hwnd == hwnd
                and control.enabled
                and control.control_type.casefold() in ready_types
                and (control.name or control.automation_id or control.value)
            ]
            if ready_controls:
                ready_control = ready_controls[0]
                return {
                    **launch_result,
                    "uia_ready": True,
                    "ready_control": {
                        "name": ready_control.name,
                        "automation_id": ready_control.automation_id,
                        "control_type": ready_control.control_type,
                    },
                    "ready_latency_ms": round((time.monotonic() - started_at) * 1000.0, 2),
                }
            if snapshot.blocked:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(_UWP_LAUNCH_READY_POLL_S, remaining))

        detail = (
            last_snapshot.skipped_reason
            if last_snapshot is not None and last_snapshot.skipped_reason
            else f"no enabled interactive UIA child control for hwnd={hwnd}"
        )
        return {
            **launch_result,
            "ok": False,
            "error": "app_uia_not_ready",
            "detail": detail,
        }

    def _auto_compile_verified_run(
        self,
        run_result: StreamRunResult,
        state_snapshots: Sequence[UIASnapshot],
        *,
        fsm_dir: Any = None,
    ) -> None:
        _auto_compile_verified_run_impl(
            self,
            run_result,
            state_snapshots,
            fsm_dir=fsm_dir,
            get_virtual_screen_bounds_fn=get_virtual_screen_bounds,
            vision_bus_cls=LiveVisionBus,
        )

    def execute_action(
        self,
        action: dict[str, Any],
        *,
        planner_snapshot: UIASnapshot | None = None,
        target_hwnd: int | None = None,
    ) -> tuple[dict[str, Any], str]:
        """Dispatch one OS verb using Hybrid GUI-API Priority. Returns (result, route)."""
        return _dispatch_action(
            self,
            action,
            planner_snapshot=planner_snapshot,
            target_hwnd=target_hwnd,
            launch_resolved_app_fn=launch_resolved_app,
            focus_window_native_fn=focus_window_native,
            read_clipboard_text_fn=read_clipboard_text,
        )

    def ground_visual_target(
        self,
        query: str,
        *,
        frame_bgr: Any = None,
        vlm_point_fn: Optional[Callable[[Any, str], tuple[float, float]]] = None,
        second_opinion_candidates: Sequence[tuple[float, float]] = (),
    ) -> dict[str, Any]:
        """Resolve an unlabeled visual control via training-free GroundCascade (LFM3-VL-2B)."""
        from .live_vision_bus import LiveVisionBus  # noqa: PLC0415
        from .vision_grounder import GroundCascade, query_vlm_point_local  # noqa: PLC0415

        frame = frame_bgr
        owns_bus = False
        bus = self.vision_bus
        if frame is None:
            if bus is None:
                bus = LiveVisionBus(privacy_blinder=self.privacy_blinder)
                owns_bus = True
            pkt = bus.capture_once()
            if owns_bus:
                bus.stop()
            if pkt.redacted:
                return {"ok": False, "blocked": True, "error": pkt.redacted_reason}
            frame = pkt.frame

        fn = vlm_point_fn or query_vlm_point_local
        cascade = GroundCascade()
        res = cascade.ground(
            frame,
            query,
            context_fn=fn,
            detail_fn=fn,
            second_opinion_candidates=second_opinion_candidates,
        )
        return res.to_dict()

    def run_instant_command(self, text: str) -> Optional[dict[str, Any]]:
        """Route a `<1 ms` stateful grammar command through the active mode & safety gate."""
        gm = self.grammar.match(text)
        if not gm.matched or gm.action is None:
            return None
        t0 = time.perf_counter()
        res, route = self.execute_action(gm.action)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        if (
            res.get("ok")
            and gm.action.get("op") in _POST_ACTION_OBSERVATION_VERBS
            and not res.get("dry_run")
            and route != "overlay"
        ):
            invalidate = getattr(self.uia, "invalidate_cache", None)
            if callable(invalidate):
                invalidate()
        if res.get("ok") and not res.get("dry_run"):
            self.grammar.record_verified(gm.action)
        if self.clock_profiler is not None:
            self.clock_profiler.record(
                SixClockRecord(
                    run_id=f"instant_{int(time.time() * 1000)}",
                    step_index=0,
                    op=str(gm.action.get("op") or ""),
                    mode=self.mode,
                    inference_ms=gm.latency_ms,
                    dispatch_ms=dt_ms,
                    ok=bool(res.get("ok")),
                )
            )
        return {
            "ok": bool(res.get("ok")),
            "source": gm.source,
            "relative": gm.relative,
            "mode": self.mode,
            "action": gm.action,
            "route": route,
            "result": res,
            "latency_ms": round(gm.latency_ms + dt_ms, 3),
        }

    def run_smart(
        self,
        goal: str,
        *,
        semantic_router: Any = None,
        fsm_dir: Any = None,
        max_turns: int = 5,
    ) -> dict[str, Any]:
        """Unified Hyperdrive entrypoint: Instant Grammar -> PreAct 0-LLM FSM -> Live SSE Stream."""
        # 1. <1 ms stateful relative grammar
        inst = self.run_instant_command(goal)
        if inst is not None:
            return {"ok": inst["ok"], "tier": "instant_grammar", "llm_calls": 0, **inst}

        # 2. Layer 0 PreAct verified FSM replay (0 LLM calls, auto-falls back to stream on mismatch)
        from .preact_fsm import PreActReplayer, PreActStore  # noqa: PLC0415

        store = PreActStore(fsm_dir=fsm_dir)
        hit = semantic_router.match_preact_fsm(goal) if (semantic_router and hasattr(semantic_router, "match_preact_fsm")) else None
        if hit is None:
            m = store.match_goal(goal)
            if m is not None:
                hit = {"fsm": m[0], "slots": m[1], "slug": m[0].slug, "llm_calls": 0}
        if hit is not None:
            replayer = PreActReplayer(executor=self, store=store, critic=self.critic)
            rep = replayer.replay(hit["fsm"], hit["slots"], goal=goal, fallback_to_stream=True)
            return {"tier": rep.get("mode", "preact_replay"), **rep}

        # 3. Live NDJSON SSE streaming with `-cram` KV prefix cache + UndoJournal + 6 clocks
        res = self.run_stream_goal(
            goal,
            max_turns=max_turns,
            auto_compile_fsm=True,
            fsm_dir=fsm_dir,
        )
        out = {"tier": "stream_executor", "llm_calls": res.turns, **res.to_dict()}
        if not res.ok:
            reason = (
                res.abort_reason
                or (res.failed_steps[-1].get("error") if res.failed_steps else None)
                or "max_turns_reached_without_done"
            )
            out["failure_reason"] = reason
            logger.warning(
                "run_smart failed for goal=%r: reason=%s turns=%s failed_steps=%s",
                goal[:80],
                reason,
                res.turns,
                res.failed_steps,
            )
        return out

    def run_stream_goal(
        self,
        goal: str,
        *,
        model: Optional[str] = None,
        max_turns: int = 5,
        initial_actions: Optional[Sequence[dict[str, Any]]] = None,
        check_foreground_drift: bool = True,
        wait_on_pause: bool = False,
        auto_compile_fsm: bool = False,
        fsm_dir: Any = None,
    ) -> StreamRunResult:
        """Execute a multi-turn streaming desktop goal with immediate NDJSON dispatch."""
        t_start = time.monotonic()
        run_id = f"run_{int(t_start * 1000)}"
        self.active_run_id = run_id
        self.active_goal = str(goal or "")
        use_model = model or self.model
        res = StreamRunResult(
            ok=False,
            goal=goal,
            model=use_model,
            turns=0,
            action_speed=self.action_speed,
            model_speed=self.model_speed,
        )
        history: list[str] = []
        pending_steers: list[str] = []
        prev_exec_ts: Optional[float] = None
        prev_step_end_ts: float = t_start
        total_cache_n = 0
        total_prompt_n = 0
        action_snapshots: list[UIASnapshot] = []
        done_reached = False
        awaiting_post_action_observation = False
        run_target_hwnd = 0
        use_planner_context = self._stream_fn is None and initial_actions is None

        if self.overlay is not None and self.overlay.is_running:
            self.overlay.set_status(goal[:32], active=True, paused=False)

        if self.interrupt_hook is not None and not self.interrupt_hook.hard_stop_event.is_set():
            if IS_WINDOWS and use_planner_context and not self.interrupt_hook.is_running:
                self.interrupt_hook.start()
            self.interrupt_hook.arm_baseline()

        try:
            for turn in range(1, max(1, int(max_turns)) + 1):
                res.turns = turn
                if self.interrupt_hook is not None and self.interrupt_hook.is_hard_stopped:
                    res.aborted = True
                    res.abort_reason = self.interrupt_hook.last_abort.reason if self.interrupt_hook.last_abort else "hard_stop"
                    res.final_control_state = ControlState.HARD_STOP.value
                    break

                # Wait cleanly if paused by human yield until Resume or Hard Stop
                if self.interrupt_hook is not None and self.interrupt_hook.is_paused:
                    res.final_control_state = ControlState.PAUSED_HUMAN_CONTROL.value
                    if self.overlay is not None and self.overlay.is_running:
                        self.overlay.set_paused(True)
                    if not wait_on_pause:
                        res.aborted = True
                        res.abort_reason = self.interrupt_hook.last_abort.reason if self.interrupt_hook.last_abort else "paused_human_control"
                        break
                    while self.interrupt_hook.is_paused and not self.interrupt_hook.is_hard_stopped:
                        time.sleep(0.02)
                    if self.interrupt_hook.is_hard_stopped:
                        res.aborted = True
                        res.abort_reason = self.interrupt_hook.last_abort.reason if self.interrupt_hook.last_abort else "hard_stop"
                        res.final_control_state = ControlState.HARD_STOP.value
                        break
                    res.resumed_count += 1
                    res.final_control_state = ControlState.RUNNING.value
                    if self.overlay is not None and self.overlay.is_running:
                        self.overlay.set_paused(False)

                if self.actuator.abort_event.is_set() and (self.interrupt_hook is None or not self.interrupt_hook.is_paused):
                    res.aborted = True
                    res.abort_reason = "abort_event"
                    break

                # Keep observing the app explicitly launched/focused by this run even if another window takes focus.
                snap = (
                    self.uia.snapshot_foreground(hwnd=run_target_hwnd)
                    if use_planner_context and run_target_hwnd
                    else self.uia.snapshot_foreground()
                )
                if (
                    use_planner_context
                    and not run_target_hwnd
                    and turn == 1
                    and not snap.blocked
                    and not snap.skipped_reason
                    and snap.hwnd
                ):
                    run_target_hwnd = snap.hwnd
                if self.require_post_action_observation and awaiting_post_action_observation:
                    if snap.blocked or snap.skipped_reason or not snap.hwnd or not snap.controls:
                        res.failed_steps.append(
                            {
                                "op": "done",
                                "error": "post_action_observation_unavailable",
                                "detail": (
                                    "A fresh readable UIA snapshot is required after desktop actions; "
                                    f"snapshot unavailable: {snap.skipped_reason or 'no_controls'}."
                                ),
                            }
                        )
                        break
                    awaiting_post_action_observation = False
                delta_text = snap.to_prompt_text(
                    wrap_ring3=True, max_items=PLANNER_MAX_ITEMS
                )
                guide_context = self._guided_target_context(goal, snap)
                if guide_context:
                    delta_text = f"{delta_text}\n{guide_context}"

                # Inject any pending live mid-task steers into the KV-cached user turn (token 0 unchanged!)
                incoming_steers = pending_steers + self._drain_steer()
                pending_steers.clear()
                if incoming_steers:
                    for st in incoming_steers:
                        history.append(f"[USER_STEER]: {st}")
                        res.steers_applied += 1

                turn_start_hwnd, turn_start_title, turn_start_proc = get_foreground_window_info()
                window_changed_by_us = False
                stats: dict[str, int] = {"cache_n": 0, "prompt_n": 0}
                parse_errors: list[str] = []

                if turn == 1 and initial_actions is not None:
                    stream_iter: Iterator[tuple[dict[str, Any], float]] = iter(
                        [(dict(a), time.monotonic()) for a in initial_actions]
                    )
                else:
                    msgs = self._build_messages(goal, history, delta_text)
                    if self._stream_fn is not None:
                        text_chunks, stats_inj = self._stream_fn(msgs, use_model)
                        stats.update(stats_inj or {})
                        stream_iter = _iter_ndjson_from_text_chunks(text_chunks, errors=parse_errors)
                    else:
                        text_chunks = self._stream_sse_llama_swap(msgs, use_model, stats_out=stats)
                        stream_iter = _iter_ndjson_from_text_chunks(text_chunks, errors=parse_errors)

                turn_actions = 0
                steered_mid_turn = False
                for action, parsed_ts in stream_iter:
                    # Gate 0: live mid-task steer flushes ALL remaining queued lines without killing session!
                    new_steers = self._drain_steer()
                    if new_steers:
                        pending_steers.extend(new_steers)
                        steered_mid_turn = True
                    if steered_mid_turn:
                        res.flushed_lines += 1
                        break

                    # Gate 1: Pause / Hard Stop immediately flushes remaining stream lines
                    if self.interrupt_hook is not None and self.interrupt_hook.is_hard_stopped:
                        res.aborted = True
                        res.abort_reason = self.interrupt_hook.last_abort.reason if self.interrupt_hook.last_abort else "hard_stop"
                        res.final_control_state = ControlState.HARD_STOP.value
                        res.flushed_lines += 1
                        continue
                    if self.interrupt_hook is not None and self.interrupt_hook.is_paused:
                        res.final_control_state = ControlState.PAUSED_HUMAN_CONTROL.value
                        res.flushed_lines += 1
                        continue
                    if self.actuator.abort_event.is_set():
                        res.aborted = True
                        res.abort_reason = (
                            self.interrupt_hook.last_abort.reason
                            if self.interrupt_hook and self.interrupt_hook.last_abort
                            else "abort_event"
                        )
                        res.flushed_lines += 1
                        continue

                    # Gate 2: Monotonic timestamp freshness
                    age_ms = (time.monotonic() - parsed_ts) * 1000.0
                    if age_ms > self.max_queue_age_ms:
                        res.flushed_lines += 1
                        continue

                    op = action["op"]
                    arithmetic_correction = False
                    expression = (
                        _extract_arithmetic_expression(goal)
                        if use_planner_context and not _snapshot_has_editable_control(snap)
                        else ""
                    )
                    if (
                        (
                            op == "ui_invoke"
                            or (
                                op == "done"
                                and not any(record.ok for record in res.executed)
                            )
                        )
                        and use_planner_context
                        and not _snapshot_has_editable_control(snap)
                        and expression
                    ):
                        action = {"op": "type", "text": expression}
                        op = "type"
                        arithmetic_correction = True
                    # Gate 3: Keep physical input on the observed target; silent UIA uses its explicit HWND.
                    action_target_hwnd = (
                        run_target_hwnd or snap.hwnd if use_planner_context else 0
                    )
                    silent_uia_targeted = (
                        use_planner_context
                        and op in {"ui_invoke", "ui_set_text"}
                        and bool(action_target_hwnd)
                        and snap.hwnd == action_target_hwnd
                    )
                    if (
                        use_planner_context
                        and op in {"ui_invoke", "ui_set_text"}
                        and action_target_hwnd
                        and snap.hwnd != action_target_hwnd
                    ):
                        res.flushed_lines += 1
                        res.failed_steps.append(
                            {
                                "op": op,
                                "action": action,
                                "error": "uia_snapshot_target_mismatch",
                                "detail": (
                                    f"Planner snapshot HWND {snap.hwnd} does not match "
                                    f"the live target HWND {action_target_hwnd}."
                                ),
                            }
                        )
                        break
                    foreground_input = op in {
                        "click",
                        "drag",
                        "move",
                        "scroll",
                        "type",
                        "press",
                        "hotkey",
                        "paste",
                    }
                    if (
                        IS_WINDOWS
                        and use_planner_context
                        and foreground_input
                        and not self.unattended
                        and (
                            self.interrupt_hook is None
                            or not self.interrupt_hook.is_running
                        )
                    ):
                        res.flushed_lines += 1
                        res.failed_steps.append(
                            {
                                "op": op,
                                "action": action,
                                "error": "human_input_monitor_unavailable",
                                "detail": (
                                    getattr(self.interrupt_hook, "hook_error", None)
                                    or "Physical input requires an active low-level human-input hook."
                                ),
                            }
                        )
                        break
                    if (
                        IS_WINDOWS
                        and check_foreground_drift
                        and not window_changed_by_us
                        and self.mode != "dry_run"
                        and (turn_start_hwnd or action_target_hwnd)
                        and op not in ("launch", "focus", "done", "ink_box", "ink_circle", "ink_arrow", "ink_note", "ink_clear", "guide_only", "confirm", "wait_change", "desktop_left", "desktop_right", "switch_window")
                        and not silent_uia_targeted
                    ):
                        preflight_started = time.perf_counter()
                        cur_hwnd = _get_foreground_hwnd()
                        res.foreground_preflight_ms.append(
                            (time.perf_counter() - preflight_started) * 1000.0
                        )
                        expected_hwnd = action_target_hwnd or turn_start_hwnd
                        if expected_hwnd and cur_hwnd != expected_hwnd:
                            cur_hwnd, cur_title, cur_proc = get_foreground_window_info()
                            expected_title = snap.title if snap.hwnd == expected_hwnd else turn_start_title
                            expected_proc = snap.process_name if snap.hwnd == expected_hwnd else turn_start_proc
                            same_target = _same_foreground_target(
                                expected_hwnd,
                                cur_hwnd,
                                expected_title,
                                cur_title,
                                expected_proc,
                                cur_proc,
                            )
                            if same_target and not _is_window_alive(expected_hwnd):
                                run_target_hwnd = cur_hwnd
                                action_target_hwnd = cur_hwnd
                            elif foreground_input and action_target_hwnd:
                                recovery = self._recover_passive_foreground_drift(
                                    action_target_hwnd
                                )
                                if recovery.get("ok"):
                                    turn_start_hwnd = action_target_hwnd
                                    turn_start_title = snap.title
                                    turn_start_proc = snap.process_name
                                else:
                                    res.flushed_lines += 1
                                    res.failed_steps.append(
                                        {
                                            "op": op,
                                            "action": action,
                                            "error": recovery.get("error", "foreground_drift"),
                                            "detail": recovery.get("detail", ""),
                                        }
                                    )
                                    break
                            else:
                                current_target = cur_proc or f"hwnd:{cur_hwnd}"
                                res.flushed_lines += 1
                                res.failed_steps.append(
                                    {
                                        "op": op,
                                        "action": action,
                                        "error": f"foreground_drift:{expected_proc}->{current_target}",
                                    }
                                )
                                break

                    # Decoupled Action Speed inter-step pacing
                    if turn_actions > 0 and self.step_gap_ms > 0:
                        time.sleep(self.step_gap_ms / 1000.0)

                    if arithmetic_correction:
                        escape_action = {"op": "press", "key": "escape"}
                        escape_t = time.monotonic()
                        try:
                            escape_res, escape_route = self.execute_action(
                                escape_action,
                                planner_snapshot=snap,
                                target_hwnd=action_target_hwnd or snap.hwnd,
                            )
                        except (PausedError, AbortError, InputDispatchError) as exc:
                            escape_res = {"ok": False, "error": str(exc)}
                            escape_route = "physical_input"
                        escape_ok = bool(escape_res.get("ok"))
                        escape_rec = ActionExecutionRecord(
                            index=len(res.executed),
                            op="press",
                            action=escape_action,
                            parsed_at=parsed_ts,
                            executed_at=escape_t,
                            latency_ms=round((time.monotonic() - escape_t) * 1000.0, 2),
                            route=escape_route,
                            result=escape_res,
                            ok=escape_ok,
                        )
                        res.executed.append(escape_rec)
                        action_snapshots.append(snap)
                        history.append(
                            f"{json.dumps(escape_action)} -> {'OK' if escape_ok else escape_res.get('error', 'ERR')}"
                        )
                        turn_actions += 1
                        res.inter_action_gaps_ms.append(
                            (escape_t - t_start) * 1000.0
                        )
                        prev_exec_ts = escape_t
                        prev_step_end_ts = escape_t
                        if escape_route == "physical_input":
                            res.physical_input_hits += 1
                        if escape_ok:
                            self.grammar.record_verified(escape_action)
                            awaiting_post_action_observation = True
                            invalidate = getattr(self.uia, "invalidate_cache", None)
                            if callable(invalidate):
                                invalidate()
                        else:
                            res.failed_steps.append(
                                {
                                    "op": "press",
                                    "action": escape_action,
                                    "error": escape_res.get("error", ""),
                                    "result": escape_res,
                                }
                            )
                            break

                    t_act = time.monotonic()
                    if not res.executed:
                        res.time_to_first_action_ms = (t_act - t_start) * 1000.0
                    if prev_exec_ts is not None:
                        res.inter_action_gaps_ms.append((t_act - prev_exec_ts) * 1000.0)
                    prev_exec_ts = t_act
                    claimed_result = (
                        _extract_numeric_result_claim(
                            str(action.get("result") or action.get("summary") or "")
                        )
                        if op == "done"
                        else ""
                    )
                    expected_result = _expected_arithmetic_result(goal) if op == "done" else ""

                    try:
                        if op == "done" and not any(
                            record.ok and record.op not in ("done", "confirm")
                            for record in res.executed
                        ):
                            act_res = {
                                "ok": False,
                                "error": "completion_without_actions",
                                "detail": "A desktop run cannot report success before executing an action.",
                            }
                            route = "control"
                        elif (
                            self.require_post_action_observation
                            and op == "done"
                            and awaiting_post_action_observation
                        ):
                            history.append(
                                "Completion withheld: a fresh UIA screen observation is required after the latest desktop action."
                            )
                            break
                        elif (
                            use_planner_context
                            and expected_result
                            and (
                                (claimed_result and claimed_result != expected_result)
                                or not _snapshot_confirms_numeric_result(snap, expected_result)
                            )
                        ):
                            act_res = {
                                "ok": False,
                                "error": "completion_result_not_observed",
                                "detail": (
                                    "The observed read-only result does not confirm "
                                    f"the expected arithmetic result {expected_result}."
                                ),
                            }
                            route = "control"
                        elif claimed_result and not _snapshot_confirms_numeric_result(snap, claimed_result):
                            act_res = {
                                "ok": False,
                                "error": "completion_result_not_observed",
                                "detail": (
                                    "A read-only Display/Result control did not confirm "
                                    f"the claimed numeric result {claimed_result}."
                                ),
                            }
                            route = "control"
                        else:
                            if use_planner_context:
                                act_res, route = self.execute_action(
                                    action,
                                    planner_snapshot=snap,
                                    target_hwnd=action_target_hwnd or snap.hwnd,
                                )
                            else:
                                act_res, route = self.execute_action(action)
                    except PausedError:
                        res.final_control_state = ControlState.PAUSED_HUMAN_CONTROL.value
                        res.flushed_lines += 1
                        break
                    except AbortError as exc:
                        res.aborted = True
                        res.abort_reason = exc.reason
                        res.final_control_state = ControlState.HARD_STOP.value
                        res.flushed_lines += 1
                        break
                    except InputDispatchError as exc:
                        act_res = {"ok": False, **exc.to_result()}
                        route = "physical_input"

                    dt_ms = (time.monotonic() - t_act) * 1000.0
                    ok = bool(act_res.get("ok"))
                    # Real app_response_ms clock via DXGI/GDI dirty-rect settlement when vision_bus is active
                    app_resp_ms = float(act_res.get("elapsed_ms", 0.0) or 0.0)
                    if (
                        ok
                        and self.measure_app_response
                        and self.vision_bus is not None
                        and self.mode in ("background", "drive")
                        and op not in ("done", "wait_change", "ink_box", "ink_circle", "ink_arrow", "ink_note", "ink_clear", "guide_only", "confirm")
                    ):
                        try:
                            chg = self.vision_bus.wait_for_visual_change(timeout_ms=600)
                            app_resp_ms = float(chg.get("elapsed_ms", app_resp_ms) or app_resp_ms)
                        except Exception:  # noqa: BLE001
                            pass
                    if self.clock_profiler is not None:
                        step_xport_ms = max(0.0, (t_act - max(parsed_ts, prev_step_end_ts)) * 1000.0)
                        self.clock_profiler.record(
                            SixClockRecord(
                                run_id=run_id,
                                step_index=len(res.executed),
                                op=op,
                                mode=self.mode,
                                observation_ms=float(getattr(snap, "latency_ms", 0.0) or 0.0),
                                transport_ms=round(step_xport_ms, 3),
                                inference_ms=0.0 if (turn == 1 and initial_actions is not None) else round(dt_ms * 0.1, 3),
                                dispatch_ms=round(dt_ms, 3),
                                app_response_ms=round(app_resp_ms, 3),
                                feedback_ms=0.25,
                                ok=ok,
                            )
                        )
                    if op in _POST_ACTION_OBSERVATION_VERBS and not act_res.get("dry_run") and route != "overlay":
                        invalidate = getattr(self.uia, "invalidate_cache", None)
                        if callable(invalidate):
                            invalidate()
                    prev_step_end_ts = time.monotonic()
                    if ok and op not in ("done", "confirm"):
                        self.grammar.record_verified(action)
                    if (
                        ok
                        and op in _POST_ACTION_OBSERVATION_VERBS
                        and not act_res.get("dry_run")
                        and route != "overlay"
                    ):
                        awaiting_post_action_observation = True
                    turn_actions += 1
                    if route == "api_priority":
                        res.api_priority_hits += 1
                    elif route == "physical_input":
                        res.physical_input_hits += 1
                    if op == "guide_only" and act_res.get("clicks", 0) == 0:
                        res.zero_click_teach = True
                    if op in ("launch", "focus") and ok:
                        launched_hwnd = int(act_res.get("hwnd") or 0)
                        if launched_hwnd:
                            run_target_hwnd = launched_hwnd
                        window_changed_by_us = True
                        time.sleep(0.12)
                        turn_start_hwnd, _ft, turn_start_proc = get_foreground_window_info()
                        window_changed_by_us = False

                    rec = ActionExecutionRecord(
                        index=len(res.executed),
                        op=op,
                        action=action,
                        parsed_at=parsed_ts,
                        executed_at=t_act,
                        latency_ms=round(dt_ms, 2),
                        route=route,
                        result=act_res,
                        ok=ok,
                    )
                    res.executed.append(rec)
                    action_snapshots.append(snap)
                    history.append(f"{json.dumps(action)} -> {'OK' if ok else act_res.get('error', 'ERR')}")

                    if not ok:
                        res.failed_steps.append({"op": op, "action": action, "error": act_res.get("error", ""), "result": act_res})
                        break
                    if arithmetic_correction:
                        enter_action = {"op": "press", "key": "enter"}
                        enter_t = time.monotonic()
                        try:
                            enter_res, enter_route = self.execute_action(
                                enter_action,
                                planner_snapshot=snap,
                                target_hwnd=action_target_hwnd or snap.hwnd,
                            )
                        except (PausedError, AbortError, InputDispatchError) as exc:
                            enter_res = {"ok": False, "error": str(exc)}
                            enter_route = "physical_input"
                        enter_ok = bool(enter_res.get("ok"))
                        enter_rec = ActionExecutionRecord(
                            index=len(res.executed),
                            op="press",
                            action=enter_action,
                            parsed_at=parsed_ts,
                            executed_at=enter_t,
                            latency_ms=round((time.monotonic() - enter_t) * 1000.0, 2),
                            route=enter_route,
                            result=enter_res,
                            ok=enter_ok,
                        )
                        res.executed.append(enter_rec)
                        action_snapshots.append(snap)
                        history.append(
                            f"{json.dumps(enter_action)} -> {'OK' if enter_ok else enter_res.get('error', 'ERR')}"
                        )
                        turn_actions += 1
                        res.inter_action_gaps_ms.append(
                            (enter_t - t_act) * 1000.0
                        )
                        prev_exec_ts = enter_t
                        prev_step_end_ts = enter_t
                        if enter_route == "physical_input":
                            res.physical_input_hits += 1
                        if enter_ok:
                            self.grammar.record_verified(enter_action)
                            awaiting_post_action_observation = True
                            invalidate = getattr(self.uia, "invalidate_cache", None)
                            if callable(invalidate):
                                invalidate()
                        else:
                            res.failed_steps.append(
                                {
                                    "op": "press",
                                    "action": enter_action,
                                    "error": enter_res.get("error", ""),
                                    "result": enter_res,
                                }
                            )
                            break
                    if op == "done":
                        res.summary = str(act_res.get("result") or "done")
                        done_reached = True
                        break
                    if op in {"launch", "focus"} and ok:
                        history.append(
                            "A fresh UIA observation is required before the next action."
                        )
                        break

                for error in parse_errors:
                    if error not in res.protocol_errors:
                        res.protocol_errors.append(error)
                if parse_errors and turn_actions > 0 and not done_reached and not res.aborted:
                    res.failed_steps.append(
                        {
                            "error": "invalid_action_stream_after_dispatch",
                            "detail": (
                                "The model stream mixed valid actions with invalid output; "
                                "the run was stopped after the already dispatched actions."
                            ),
                        }
                    )
                if (
                    turn_actions == 0
                    and not done_reached
                    and not res.aborted
                    and not self.actuator.abort_event.is_set()
                    and not steered_mid_turn
                    and not pending_steers
                    and not (self.interrupt_hook and self.interrupt_hook.is_paused)
                ):
                    if parse_errors:
                        res.failed_steps.append(
                            {
                                "error": "invalid_action_stream",
                                "detail": "The model response contained no valid allowlisted desktop action.",
                            }
                        )
                    else:
                        res.failed_steps.append(
                            {
                                "error": "no_action_emitted",
                                "detail": "The model response did not contain a desktop action.",
                            }
                        )
                total_cache_n += int(stats.get("cache_n", 0))
                total_prompt_n += int(stats.get("prompt_n", 0))
                if done_reached or res.aborted or (
                    res.failed_steps
                    and (
                        res.failed_steps[-1].get("error") == "completion_without_actions"
                        or res.failed_steps[-1].get("error") == "invalid_action_stream_after_dispatch"
                        or str(res.failed_steps[-1].get("error", "")).startswith("foreground_drift:")
                    )
                ):
                    break
                if steered_mid_turn or pending_steers:
                    continue
                if self.interrupt_hook is not None and self.interrupt_hook.is_paused:
                    continue
                if turn_actions == 0:
                    break
        finally:
            self.actuator.release_all(force_all_modifiers=False)
            if self.interrupt_hook is not None:
                self.interrupt_hook.disarm()
            if self.overlay is not None and self.overlay.is_running and self.overlay.mode != "teach":
                self.overlay.clear()

        res.total_ms = (time.monotonic() - t_start) * 1000.0
        if (
            self.require_post_action_observation
            and awaiting_post_action_observation
            and not res.aborted
            and not res.failed_steps
        ):
            res.failed_steps.append(
                {
                    "op": "done",
                    "error": "post_action_observation_required",
                    "detail": "The run ended before a fresh UIA snapshot could verify the latest desktop action.",
                }
            )
        res.prefix_cache_tokens = total_cache_n
        res.prompt_tokens = total_prompt_n
        denom = total_cache_n + total_prompt_n
        res.prefix_cache_hit_rate = (total_cache_n / denom) if denom > 0 else 0.0
        if res.inter_action_gaps_ms:
            s_gaps = sorted(res.inter_action_gaps_ms)
            res.median_inter_action_gap_ms = s_gaps[len(s_gaps) // 2]
        if res.final_control_state == ControlState.IDLE.value:
            res.final_control_state = (
                ControlState.HARD_STOP.value
                if res.aborted
                else (ControlState.PAUSED_HUMAN_CONTROL.value if (self.interrupt_hook and self.interrupt_hook.is_paused) else ControlState.IDLE.value)
            )
        res.ok = done_reached and not res.aborted
        if auto_compile_fsm:
            self._auto_compile_verified_run(res, action_snapshots, fsm_dir=fsm_dir)
        return res

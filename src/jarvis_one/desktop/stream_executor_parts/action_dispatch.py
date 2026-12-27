"""Hybrid GUI-API Priority action dispatcher for HyperdriveStreamExecutor."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any, Optional

from ..risk_gate import assess_pre_action_risk, run_cancellable_countdown
from ..uia_delta import UIASnapshot
from ..win32_actuation import check_uipi_target
from .action_validation import _match_uia_control
from .overlay_actions import OVERLAY_VERBS, execute_overlay_action
from .prompts_and_schemas import SUPPORTED_VERBS, _INVOKABLE_CONTROL_TYPES
from .safety_guards import _needs_delete_confirm


def dispatch_action(
    executor: Any,
    action: dict[str, Any],
    *,
    planner_snapshot: UIASnapshot | None = None,
    target_hwnd: int | None = None,
    launch_resolved_app_fn: Callable[[Any], dict[str, Any]],
    focus_window_native_fn: Callable[..., dict[str, Any]],
    read_clipboard_text_fn: Callable[[], str],
) -> tuple[dict[str, Any], str]:
    """Dispatch one OS verb using Hybrid GUI-API Priority. Returns (result, route)."""
    op = str(action.get("op") or "").strip().lower()
    if op not in SUPPORTED_VERBS:
        return {"ok": False, "error": f"unsupported_verb:{op}"}, "control"

    # Synchronous delete-only [y/N] guard across ALL verbs
    needs_confirm, reason = _needs_delete_confirm(action)
    if needs_confirm:
        if reason.startswith("BLOCKED:"):
            return {"ok": False, "blocked": True, "error": reason}, "safety"
        if executor.confirm_fn is None:
            return {"ok": False, "approval_required": True, "reason": reason}, "safety"
        if not bool(executor.confirm_fn(reason)):
            return {"ok": False, "denied": True, "reason": reason}, "safety"
        if op == "confirm":
            return {"ok": True, "confirmed": True, "prompt": reason}, "safety"

    if op == "done":
        return {"ok": True, "result": str(action.get("result") or action.get("summary") or "done")}, "control"

    # UIPI check before targeting any explicit elevated window HWND
    if action.get("hwnd") and op not in ("ink_box", "ink_circle", "ink_arrow", "ink_note", "ink_clear", "guide_only", "focus"):
        uipi = check_uipi_target(int(action["hwnd"]))
        if uipi.get("blocked"):
            return {"ok": False, "uipi_blocked": True, "error": "uipi_blocked", "detail": uipi}, "safety"

    # Pre-action 3s cancellable countdown strictly for high-consequence external side-effects
    eff_class = str(action.get("effect_class") or "").strip().lower()
    if eff_class and executor.mode != "dry_run":
        decision = assess_pre_action_risk(
            effect_class=eff_class,
            target=str(action.get("target") or action.get("recipient") or ""),
            ring0_goal=executor.active_goal,
            countdown_s=float(action.get("countdown_s", 3.0)),
        )
        if decision.requires_countdown:
            cd = run_cancellable_countdown(
                decision,
                cancel_event=executor.actuator.abort_event,
                on_tick=(lambda _s, txt: executor.overlay.set_status(txt[:72], active=True)) if (executor.overlay and executor.overlay.is_running) else None,
            )
            if cd.get("cancelled"):
                return {"ok": False, "cancelled": True, "error": "risk_countdown_cancelled", "prompt": decision.prompt}, "safety"

    # dry_run mode: run safety checks + move overlay companion marker, inject ZERO UIA/SendInput events!
    if executor.mode == "dry_run" and op not in ("ink_box", "ink_circle", "ink_arrow", "ink_note", "ink_clear", "guide_only"):
        tx = float(action.get("x", action.get("x1", 0.5)))
        ty = float(action.get("y", action.get("y1", 0.5)))
        if executor.overlay is not None:
            executor.overlay.set_companion("dry_run", tx, ty)
            executor.overlay.show_box(max(0.0, tx - 0.025), max(0.0, ty - 0.025), 0.05, 0.05, label=f"DRY: {op}", ttl_ms=900)
        entry = {"op": op, "action": dict(action), "would_inject": False, "ts": time.monotonic()}
        executor.dry_run_log.append(entry)
        return {"ok": True, "dry_run": True, "would_fire": dict(action), "injected": 0}, "dry_run"

    # guide mode: convert clicks/invokes into zero-click overlay highlights
    if executor.mode == "guide" and op in ("click", "ui_invoke", "ui_set_text"):
        return executor.execute_action({**action, "op": "guide_only"})

    if op == "launch":
        query = str(action.get("app") or action.get("target") or "").strip()
        resolved = executor._app_resolver.resolve(query)
        if resolved is None:
            return {"ok": False, "error": f"app_not_found:{query}"}, "api_priority"
        result = launch_resolved_app_fn(resolved)
        if str(resolved.kind).casefold() == "uwp" and result.get("ok"):
            result = executor._wait_for_uwp_interactive_control(result, resolved.name)
        return result, "api_priority"

    if op == "focus":
        return (
            focus_window_native_fn(
                title=str(action.get("title") or ""),
                process=str(action.get("process") or ""),
                hwnd=action.get("hwnd"),
            ),
            "api_priority",
        )

    if op == "ui_invoke":
        snapshot = planner_snapshot
        if snapshot is None:
            snapshot = (
                executor.uia.snapshot_foreground(hwnd=target_hwnd)
                if target_hwnd
                else executor.uia.snapshot_foreground()
            )
        target_name = str(action.get("name") or "")
        target_id = action.get("id")
        target_automation_id = str(action.get("automation_id") or "")
        matched, match_error, match_detail = _match_uia_control(
            snapshot,
            name=target_name,
            target_id=target_id,
            automation_id=target_automation_id,
            control_type=str(action.get("control_type") or ""),
            capability="actionable",
        )
        if matched is None:
            return {
                "ok": False,
                "error": match_error or "uia_target_not_found",
                "detail": match_detail or snapshot.skipped_reason or "",
                "target": target_name or str(target_id or target_automation_id),
            }, "api_priority"
        if not matched.enabled:
            return {"ok": False, "error": "uia_target_disabled", "target": target_name or target_id}, "api_priority"
        if matched.control_type.casefold() not in _INVOKABLE_CONTROL_TYPES:
            return {
                "ok": False,
                "error": "uia_target_not_interactive",
                "target": target_name or target_id,
                "control_type": matched.control_type,
            }, "api_priority"
        # Fast (<15 ms) stale-screen preflight check before invoking
        if action.get("hwnd") or action.get("expected_rect_px") or action.get("busy_frames"):
            pf = executor.preflight.check_desktop_target(
                hwnd=action.get("hwnd"),
                expected_rect_px=tuple(action["expected_rect_px"]) if action.get("expected_rect_px") else None,
                current_rect_px=tuple(action["current_rect_px"]) if action.get("current_rect_px") else None,
                busy_frames=int(action.get("busy_frames") or 0),
            )
            if not pf.ok:
                return {"ok": False, "stale": True, "error": f"preflight_stale:{pf.reason}", "preflight": pf.to_dict()}, "api_priority"
        res = executor.uia.invoke(
            name=matched.name,
            automation_id=matched.automation_id,
            control_type=matched.control_type,
            hwnd=snapshot.hwnd,
            raise_window=bool(
                action.get("raise_window", executor.mode != "background")
            ),
            allow_vscode=bool(action.get("allow_vscode", False)),
        )
        return res, "api_priority"

    if op == "ui_set_text":
        snapshot = planner_snapshot
        if snapshot is None:
            snapshot = (
                executor.uia.snapshot_foreground(hwnd=target_hwnd)
                if target_hwnd
                else executor.uia.snapshot_foreground()
            )
        target_name = str(action.get("name") or "")
        target_id = action.get("id")
        target_automation_id = str(action.get("automation_id") or "")
        matched, match_error, match_detail = _match_uia_control(
            snapshot,
            name=target_name,
            target_id=target_id,
            automation_id=target_automation_id,
            control_type=str(action.get("control_type") or ""),
            capability="editable",
        )
        if matched is None:
            return {
                "ok": False,
                "error": match_error or "uia_target_not_found",
                "detail": match_detail or snapshot.skipped_reason or "",
                "target": target_name or str(target_id or target_automation_id),
            }, "api_priority"
        if not matched.enabled:
            return {"ok": False, "error": "uia_target_disabled", "target": target_name or target_id}, "api_priority"
        if not matched.supports_value_input:
            return {
                "ok": False,
                "error": "uia_target_not_editable",
                "target": target_name or target_id,
                "control_type": matched.control_type,
            }, "api_priority"
        if action.get("hwnd") or action.get("expected_rect_px") or action.get("busy_frames"):
            pf = executor.preflight.check_desktop_target(
                hwnd=action.get("hwnd"),
                expected_rect_px=tuple(action["expected_rect_px"]) if action.get("expected_rect_px") else None,
                current_rect_px=tuple(action["current_rect_px"]) if action.get("current_rect_px") else None,
                busy_frames=int(action.get("busy_frames") or 0),
            )
            if not pf.ok:
                return {"ok": False, "stale": True, "error": f"preflight_stale:{pf.reason}", "preflight": pf.to_dict()}, "api_priority"
        res = executor.uia.set_value(
            str(action.get("text") or ""),
            name=matched.name,
            automation_id=matched.automation_id,
            control_type=matched.control_type,
            hwnd=snapshot.hwnd,
            raise_window=bool(
                action.get("raise_window", executor.mode != "background")
            ),
            allow_vscode=bool(action.get("allow_vscode", False)),
        )
        return res, "api_priority"


    if op in OVERLAY_VERBS:
        return execute_overlay_action(executor, op, action)

    if op == "desktop_left":
        return executor.actuator.hotkey(["win", "ctrl", "left"]), "api_priority"

    if op == "desktop_right":
        return executor.actuator.hotkey(["win", "ctrl", "right"]), "api_priority"

    if op == "switch_window":
        if action.get("title") or action.get("process"):
            return (
                focus_window_native_fn(
                    title=str(action.get("title") or ""),
                    process=str(action.get("process") or ""),
                ),
                "api_priority",
            )
        return executor.actuator.hotkey(["alt", "tab"]), "physical_input"

    if op == "wait_change":
        timeout_ms = int(action.get("timeout_ms", 1000))
        region = action.get("region")
        reg_tuple = tuple(region) if isinstance(region, (list, tuple)) and len(region) == 4 else None
        if executor.vision_bus is not None:
            return executor.vision_bus.wait_for_visual_change(reg_tuple, timeout_ms=timeout_ms), "api_priority"
        time.sleep(min(0.25, max(0.05, timeout_ms / 4000.0)))
        return {"ok": True, "waited_ms": min(250, timeout_ms // 4)}, "control"

    # Hybrid GUI-API Priority for click: if name/id supplied, try silent UIA InvokePattern first!
    if op == "click" and (action.get("name") or action.get("id") or action.get("automation_id")):
        inv = executor.uia.invoke(
            name=str(action.get("name") or ""),
            automation_id=str(action.get("id") or action.get("automation_id") or ""),
            control_type=str(action.get("control_type") or ""),
        )
        if inv.get("ok"):
            return inv, "api_priority"
        # Optional GroundCascade visual fallback when UIA lacks the control and no raw x/y supplied
        if action.get("x") is None and action.get("y") is None and action.get("allow_vision_fallback", False):
            q = str(action.get("query") or action.get("name") or action.get("id") or "").strip()
            if q:
                gc = executor.ground_visual_target(q)
                if not gc.get("ok") or gc.get("point_norm") is None:
                    if gc.get("highlight_region") and executor.overlay is not None and executor.overlay.is_running:
                        hx, hy, hw, hh = gc["highlight_region"]
                        executor.overlay.show_box(hx, hy, hw, hh, label=f"uncertain: {q[:24]}", ttl_ms=2500)
                    return {"ok": False, "uncertain": True, "error": "ground_cascade_uncertain", "ground": gc}, "vision_fallback"
                action = {**action, "x": gc["point_norm"][0], "y": gc["point_norm"][1]}

    # Physical SendInput verbs (protected by AbortEvent, PreflightGate & guaranteed try/finally release)
    if op == "click":
        if action.get("hwnd") or action.get("expected_rect_px") or action.get("busy_frames"):
            pf = executor.preflight.check_desktop_target(
                hwnd=action.get("hwnd"),
                expected_rect_px=tuple(action["expected_rect_px"]) if action.get("expected_rect_px") else None,
                current_rect_px=tuple(action["current_rect_px"]) if action.get("current_rect_px") else None,
                busy_frames=int(action.get("busy_frames") or 0),
            )
            if not pf.ok:
                return {"ok": False, "stale": True, "error": f"preflight_stale:{pf.reason}", "preflight": pf.to_dict()}, "api_priority"
        x, y = float(action.get("x", 0.5)), float(action.get("y", 0.5))
        if executor.overlay is not None and executor.overlay.is_running:
            executor.overlay.show_box(max(0.0, x - 0.025), max(0.0, y - 0.025), 0.05, 0.05, label="click", ttl_ms=500)
        return (
            executor.actuator.click(
                x,
                y,
                button=str(action.get("button") or "left"),
                double=bool(action.get("double", False)),
            ),
            "physical_input",
        )

    if op == "drag":
        return (
            executor.actuator.drag(
                float(action.get("x1", 0.2)),
                float(action.get("y1", 0.2)),
                float(action.get("x2", 0.6)),
                float(action.get("y2", 0.6)),
                button=str(action.get("button") or "left"),
                duration_ms=int(action.get("duration_ms", 160)),
            ),
            "physical_input",
        )

    if op == "move":
        return (
            executor.actuator.move(
                float(action.get("x", 0.5)),
                float(action.get("y", 0.5)),
                duration_ms=action.get("duration_ms"),
            ),
            "physical_input",
        )

    if op == "scroll":
        return (
            executor.actuator.scroll(
                delta_y=int(action.get("dy", action.get("delta_y", -3))),
                delta_x=int(action.get("dx", action.get("delta_x", 0))),
                x_norm=action.get("x"),
                y_norm=action.get("y"),
            ),
            "physical_input",
        )

    if op == "type":
        if executor.undo_journal is not None and executor.active_run_id:
            try:
                executor.undo_journal.record_gui_edit(executor.active_run_id, "foreground", edit_count=1)
            except Exception:  # noqa: BLE001
                pass
        return executor.actuator.type_text(str(action.get("text") or "")), "physical_input"

    if op == "press":
        return executor.actuator.press(str(action.get("key") or "enter")), "physical_input"

    if op == "hotkey":
        keys = action.get("keys") or []
        if isinstance(keys, str):
            keys = [k.strip() for k in keys.replace("-", "+").split("+") if k.strip()]
        return executor.actuator.hotkey(keys), "physical_input"

    if op == "paste":
        if executor.undo_journal is not None and executor.active_run_id:
            try:
                executor.undo_journal.record_clipboard(executor.active_run_id, read_clipboard_text_fn())
                executor.undo_journal.record_gui_edit(executor.active_run_id, "foreground", edit_count=1)
            except Exception:  # noqa: BLE001
                pass
        return executor.actuator.paste(str(action.get("text") or "")), "api_priority"

    return {"ok": False, "error": f"unhandled_verb:{op}"}, "control"



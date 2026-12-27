"""Zero-click overlay and Teach/Guide mode action handlers for stream_executor."""

from __future__ import annotations

from typing import Any, Optional

from ..uia_delta import UIASnapshot

OVERLAY_VERBS = frozenset({"ink_box", "ink_circle", "ink_arrow", "ink_note", "ink_clear", "guide_only"})


def execute_overlay_action(
    executor: Any,
    op: str,
    action: dict[str, Any],
) -> tuple[dict[str, Any], str]:
    if op == "ink_box":
        fg, _bg = executor._resolve_color_pair(action)
        if executor.overlay is not None and executor.overlay.is_running:
            executor.overlay.show_ink(
                float(action.get("x1", 0.1)),
                float(action.get("y1", 0.1)),
                float(action.get("x2", 0.3)),
                float(action.get("y2", 0.3)),
                label=str(action.get("label") or ""),
                color=fg,
            )
        return {"ok": True, "overlay": bool(executor.overlay and executor.overlay.is_running)}, "overlay"

    if op == "ink_circle":
        fg, bg = executor._resolve_color_pair(action)
        ann_id = ""
        if executor.overlay is not None:
            ann_id = executor.overlay.show_circle(
                float(action.get("x", 0.5)),
                float(action.get("y", 0.5)),
                float(action.get("r", 0.035)),
                label=str(action.get("label") or ""),
                color=fg,
                bg_color=bg,
                ttl_ms=int(action.get("ttl_ms", 15000)),
            )
        return {"ok": True, "annotation_id": ann_id, "cursor_moved": False, "clicks": 0}, "overlay"

    if op == "ink_arrow":
        fg, bg = executor._resolve_color_pair(action)
        ann_id = ""
        if executor.overlay is not None:
            ann_id = executor.overlay.show_arrow(
                float(action.get("x1", 0.3)),
                float(action.get("y1", 0.3)),
                float(action.get("x2", 0.5)),
                float(action.get("y2", 0.5)),
                label=str(action.get("label") or ""),
                color=fg,
                bg_color=bg,
                ttl_ms=int(action.get("ttl_ms", 15000)),
            )
        return {"ok": True, "annotation_id": ann_id, "cursor_moved": False, "clicks": 0}, "overlay"

    if op == "ink_note":
        fg, bg = executor._resolve_color_pair(action)
        ann_id = ""
        if executor.overlay is not None:
            ann_id = executor.overlay.show_note(
                float(action.get("x", 0.45)),
                float(action.get("y", 0.35)),
                str(action.get("text") or action.get("label") or ""),
                fg_color=fg,
                bg_color=bg,
                ttl_ms=int(action.get("ttl_ms", 20000)),
            )
        return {"ok": True, "annotation_id": ann_id, "cursor_moved": False, "clicks": 0}, "overlay"

    if op == "ink_clear":
        cleared = executor.overlay.clear_annotations() if executor.overlay is not None else 0
        return {"ok": True, "cleared": cleared, "cursor_moved": False}, "overlay"

    if op == "guide_only":
        # Interactive Teach Mode: locate control via UIA/coords and draw circle+arrow+note with ZERO clicks!
        fg, bg = executor._resolve_color_pair(action)
        target_name = str(action.get("name") or action.get("target") or "").strip()
        target_id = str(action.get("id") or action.get("automation_id") or "").strip()
        tx = action.get("x")
        ty = action.get("y")
        matched_ctrl = None
        source_snap: Optional[UIASnapshot] = None
        if (tx is None or ty is None) and (target_name or target_id):
            source_snap = executor.uia.snapshot_foreground()
            for c in source_snap.controls:
                if target_id and target_id.lower() in c.automation_id.lower():
                    matched_ctrl = c
                    break
                if target_name and target_name.lower() in c.name.lower():
                    matched_ctrl = c
                    break
            if matched_ctrl is not None:
                tx, ty = matched_ctrl.center_norm
        fx = float(tx) if tx is not None else 0.5
        fy = float(ty) if ty is not None else 0.5
        note_txt = str(action.get("text") or (f"Here is '{matched_ctrl.name}'" if matched_ctrl else f"Target: {target_name or 'control'}"))
        executor._last_guided_target = {
            "name": matched_ctrl.name if matched_ctrl else target_name,
            "automation_id": matched_ctrl.automation_id if matched_ctrl else target_id,
            "x": fx,
            "y": fy,
            "text": note_txt,
            "hwnd": source_snap.hwnd if source_snap is not None else 0,
            "process_name": source_snap.process_name if source_snap is not None else "",
        }
        ann_ids: list[str] = []
        if executor.overlay is not None:
            executor.overlay.set_mode("teach")
            if fg is not None:
                executor.overlay.set_theme(fg, bg)
            ann_ids.append(
                executor.overlay.show_circle(
                    fx,
                    fy,
                    float(action.get("r", 0.035)),
                    label=target_name or (matched_ctrl.name if matched_ctrl else "Guide"),
                    color=fg,
                    bg_color=bg,
                    arrow_from=(max(0.05, fx - 0.10), max(0.05, fy - 0.08)),
                    ttl_ms=int(action.get("ttl_ms", 20000)),
                )
            )
            ann_ids.append(
                executor.overlay.show_note(
                    min(0.75, fx + 0.04),
                    max(0.08, fy - 0.06),
                    note_txt,
                    fg_color=fg,
                    bg_color=bg,
                    ttl_ms=int(action.get("ttl_ms", 20000)),
                )
            )
        return {
            "ok": True,
            "mode": "teach",
            "cursor_moved": False,
            "clicks": 0,
            "target": executor._last_guided_target,
            "annotation_ids": ann_ids,
        }, "overlay"


    return {"ok": False, "error": f"unhandled_overlay_verb:{op}"}, "overlay"

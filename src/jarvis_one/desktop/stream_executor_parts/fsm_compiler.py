"""Auto-compilation of verified multi-step desktop runs into PreAct FSMs."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import Any, Optional

from ..live_vision_bus import LiveVisionBus
from ..uia_delta import UIASnapshot
from .action_validation import (
    ActionExecutionRecord,
    StreamRunResult,
    _control_confirms_numeric_result,
    _extract_numeric_result_claim,
)


def auto_compile_verified_run(
    executor: Any,
    run_result: StreamRunResult,
    state_snapshots: Sequence[UIASnapshot],
    *,
    fsm_dir: Any = None,
    get_virtual_screen_bounds_fn: Callable[[], tuple[int, int, int, int]],
    vision_bus_cls: type[Any] = LiveVisionBus,
) -> None:
    records = list(run_result.executed)
    snapshots = list(state_snapshots)
    if len(snapshots) != len(records):
        run_result.preact_compile_error = "auto_compile_skipped:missing_action_observations"
        return
    if records and records[0].op in {"launch", "focus"}:
        # Replay starts after app setup so its first predicate matches the target app.
        records = records[1:]
        snapshots = snapshots[1:]
    if (
        not run_result.ok
        or run_result.aborted
        or run_result.failed_steps
        or len(records) < 3
        or records[-1].op != "done"
        or sum(record.op != "done" for record in records) < 2
    ):
        run_result.preact_compile_error = "auto_compile_skipped:run_not_verified_multi_step"
        return
    allowed_ops = {"type", "press", "hotkey", "ui_invoke", "ui_set_text", "done"}
    if any(
        not record.ok
        or record.op not in allowed_ops
        or record.route == "dry_run"
        or record.action.get("effect_class")
        for record in records
    ):
        run_result.preact_compile_error = "auto_compile_skipped:unsafe_or_unsupported_action"
        return

    first = snapshots[0]
    if any(
        snap.blocked
        or snap.skipped_reason
        or not snap.hwnd
        or not snap.title
        or not snap.process_name
        or not snap.controls
        or (snap.hwnd, snap.process_name) != (first.hwnd, first.process_name)
        for snap in snapshots
    ):
        run_result.preact_compile_error = "auto_compile_skipped:unreadable_or_changing_window"
        return

    goal_pattern = run_result.goal.strip()
    slots: dict[str, str] = {}

    def slotize(value: str) -> Optional[str]:
        nonlocal goal_pattern
        if not value or value in slots.values():
            existing = next((name for name, known in slots.items() if known == value), None)
            return "{" + existing + "}" if existing else None
        slot_name = f"input_{len(slots)}"
        exact = re.search(re.escape(value), goal_pattern, re.IGNORECASE)
        match = exact
        if match is None and re.fullmatch(r"[0-9\s.+\-*/()%]+", value):
            compact = [char for char in value if not char.isspace()]
            if compact:
                expression_re = r"(?<!\w)" + r"\s*".join(map(re.escape, compact)) + r"(?!\w)"
                match = re.search(expression_re, goal_pattern)
        if match is None:
            return None
        slots[slot_name] = value
        goal_pattern = (
            goal_pattern[: match.start()]
            + "{" + slot_name + "}"
            + goal_pattern[match.end() :]
        )
        return "{" + slot_name + "}"

    compile_records: list[ActionExecutionRecord] = []
    for record in records:
        action = dict(record.action)
        if record.op in {"type", "ui_set_text"}:
            text = str(action.get("text") or "")
            if text:
                phone_like = bool(
                    re.fullmatch(r"\+?[\d\s().-]{9,}", text)
                    and len(re.findall(r"\d", text)) >= 10
                )
                is_arithmetic = bool(
                    re.fullmatch(r"[0-9\s.+\-*/()%]{1,64}", text)
                    and re.search(r"[+\-*/%()]", text)
                    and len(re.findall(r"\d", text)) <= 12
                    and not phone_like
                )
                if is_arithmetic:
                    compact = [char for char in text if not char.isspace()]
                    input_re = r"(?<!\w)" + r"\s*".join(map(re.escape, compact)) + r"(?!\w)"
                    if not re.search(input_re, goal_pattern):
                        run_result.preact_compile_error = (
                            "auto_compile_skipped:unmatched_arithmetic_input"
                        )
                        return
                else:
                    replacement = slotize(text)
                    if replacement is None:
                        run_result.preact_compile_error = (
                            "auto_compile_skipped:unparameterized_text_input"
                        )
                        return
                    action["text"] = replacement
        elif record.op == "ui_invoke":
            name = str(action.get("name") or "")
            if name:
                replacement = slotize(name)
                if replacement is None:
                    run_result.preact_compile_error = (
                        "auto_compile_skipped:unparameterized_control_name"
                    )
                    return
                action["name"] = replacement
        elif record.op == "done":
            action = {"op": "done", "result": "Verified completion"}
        compile_records.append(replace(record, action=action))

    if re.search(
        r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b"
        r"|\b(?:password|passcode|secret|api[\s_-]?key|token)\b",
        goal_pattern,
        re.IGNORECASE,
    ):
        run_result.preact_compile_error = "auto_compile_skipped:sensitive_goal_pattern"
        return

    final_snapshot = snapshots[-1]
    completion = str(run_result.summary or "").strip()
    numeric_claim = _extract_numeric_result_claim(completion)
    evidence_candidates = [numeric_claim] if numeric_claim else ([completion] if completion else [])
    observed_control: Optional[Any] = None
    observed_text = ""
    for candidate in evidence_candidates:
        if not candidate:
            continue
        if candidate == numeric_claim:
            observed_control = next(
                (
                    control
                    for control in final_snapshot.controls
                    if _control_confirms_numeric_result(control, candidate)
                ),
                None,
            )
        else:
            observed_control = next(
                (
                    control
                    for control in final_snapshot.controls
                    if candidate.casefold() in f"{control.name} {control.value}".casefold()
                ),
                None,
            )
        if observed_control is not None:
            observed_text = candidate
            break
    if observed_control is None:
        run_result.preact_compile_error = "auto_compile_skipped:completion_not_confirmed_by_uia"
        return

    predicates: list[dict[str, Any]] = []
    for index, (record, snapshot) in enumerate(zip(records, snapshots)):
        predicate: dict[str, Any] = {
            "window_title_contains": snapshot.title,
            "process_name": snapshot.process_name,
        }
        if index < len(snapshots) - 1:
            anchor = next(
                (control for control in snapshot.controls if control.automation_id),
                None,
            )
            if anchor is not None:
                predicate["control_automation_id"] = anchor.automation_id
            else:
                anchor = next(
                    (control for control in snapshot.controls if control.name.strip()),
                    None,
                )
                if anchor is not None:
                    predicate["control_name"] = anchor.name
        if index == len(records) - 1:
            if observed_control.automation_id:
                predicate["control_automation_id"] = observed_control.automation_id
            elif observed_control.name:
                predicate["control_name"] = observed_control.name
            if observed_control.value.strip() == observed_text:
                predicate["control_value_equals"] = observed_text
            else:
                predicate["control_text_contains"] = observed_text
        predicates.append(predicate)

    target_rect = tuple(int(value) for value in observed_control.rect_px)
    if len(target_rect) != 4 or target_rect[2] <= 0 or target_rect[3] <= 0:
        run_result.preact_compile_error = "auto_compile_skipped:verified_control_has_no_bounds"
        return
    left, top, width, height = get_virtual_screen_bounds_fn()
    x, y, rect_width, rect_height = target_rect
    x0 = max(0.0, min(1.0, (x - left) / width))
    y0 = max(0.0, min(1.0, (y - top) / height))
    x1 = max(0.0, min(1.0, (x + rect_width - left) / width))
    y1 = max(0.0, min(1.0, (y + rect_height - top) / height))
    if x1 <= x0 or y1 <= y0:
        run_result.preact_compile_error = "auto_compile_skipped:verified_control_outside_capture"
        return
    region = (x0, y0, x1 - x0, y1 - y0)
    predicates[-1]["region_norm"] = list(region)

    bus: Any = executor.vision_bus
    owns_bus = False
    try:
        if bus is None:
            bus = vision_bus_cls(privacy_blinder=executor.privacy_blinder)
            owns_bus = True
        packet = bus.capture_once()
        if packet.redacted:
            run_result.preact_compile_error = (
                f"auto_compile_skipped:privacy_blinder:{packet.redacted_reason}"
            )
            return
        if packet.frame is None:
            run_result.preact_compile_error = "auto_compile_skipped:visual_frame_unavailable"
            return

        fsm_payload = [
            {"op": record.op, "action": record.action}
            for record in compile_records
        ]
        fingerprint = json.dumps(
            {"goal_pattern": goal_pattern, "actions": fsm_payload},
            sort_keys=True,
            separators=(",", ":"),
        )
        slug = "auto_" + hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()[:20]
        from ..preact_fsm import compile_run_to_fsm  # noqa: PLC0415

        _fsm, path = compile_run_to_fsm(
            slug,
            goal_pattern,
            replace(run_result, executed=compile_records),
            name="Verified GUI workflow",
            slots=slots,
            state_predicates=predicates,
            state_crops={len(records) - 1: packet.frame},
            fsm_dir=fsm_dir,
            examples=[],
        )
        run_result.preact_compiled_path = str(path)
        run_result.preact_compile_error = ""
    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        run_result.preact_compile_error = f"{type(exc).__name__}: {exc}"
    finally:
        if owns_bus and bus is not None:
            bus.stop()



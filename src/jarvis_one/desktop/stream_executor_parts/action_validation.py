"""Action schema validation, NDJSON/tool-call parsing, UIA matching, and run records."""

from __future__ import annotations

import ast
import json
import math
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from ..uia_delta import PLANNER_MAX_ITEMS, UIAControl, UIASnapshot
from ..win32_actuation import ControlState
from .prompts_and_schemas import (
    SUPPORTED_VERBS,
    _ACTION_FIELDS,
    _ARITHMETIC_EXPRESSION_RE,
    _FENCE_RE,
    _FUNCTION_CALL_RE,
    _INVOKABLE_CONTROL_TYPES,
    _NUMERIC_RESULT_CONTEXT_RE,
    _NUMERIC_RESULT_LABEL_RE,
    _NUMERIC_TOKEN_RE,
    _PARAMETER_RE,
    _REQUIRED_ACTION_FIELDS,
    _TOOL_CALL_RE,
)

def _extract_numeric_result_claim(text: str) -> str:
    value = str(text or "").strip()
    numbers = _NUMERIC_TOKEN_RE.findall(value)
    if not numbers:
        return ""
    if len(numbers) == 1 and value == numbers[0]:
        return numbers[0].replace(",", "")
    return numbers[-1].replace(",", "") if _NUMERIC_RESULT_CONTEXT_RE.search(value) else ""


def _control_confirms_numeric_result(control: UIAControl, expected: str) -> bool:
    if (
        control.supports_value_input
        or control.control_type.casefold() in _INVOKABLE_CONTROL_TYPES
        or not _NUMERIC_RESULT_LABEL_RE.search(f"{control.name} {control.value}")
    ):
        return False
    try:
        expected_value = Decimal(str(expected).replace(",", ""))
    except InvalidOperation:
        return False
    for candidate in _NUMERIC_TOKEN_RE.findall(f"{control.name} {control.value}"):
        try:
            if Decimal(candidate.replace(",", "")) == expected_value:
                return True
        except InvalidOperation:
            continue
    return False


def _snapshot_confirms_numeric_result(snapshot: UIASnapshot, expected: str) -> bool:
    if snapshot.blocked or snapshot.skipped_reason:
        return False
    return any(_control_confirms_numeric_result(control, expected) for control in snapshot.controls)


def _extract_arithmetic_expression(goal: str) -> str:
    match = _ARITHMETIC_EXPRESSION_RE.search(str(goal or ""))
    if match is None:
        return ""
    return re.sub(r"\s+", "", match.group(0))


def _evaluate_arithmetic_expression(expression: str) -> str:
    try:
        tree = ast.parse(expression, mode="eval")
    except (SyntaxError, ValueError):
        return ""

    def evaluate(node: ast.AST) -> Decimal:
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return Decimal(str(node.value))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            value = evaluate(node.operand)
            return value if isinstance(node.op, ast.UAdd) else -value
        if isinstance(node, ast.BinOp):
            left = evaluate(node.left)
            right = evaluate(node.right)
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if isinstance(node.op, ast.Div):
                return left / right
            if isinstance(node.op, ast.Mod):
                return left % right
        raise ValueError("unsupported arithmetic")

    try:
        value = evaluate(tree.body)
    except (ArithmeticError, ValueError, ZeroDivisionError):
        return ""
    normalized = value.normalize()
    return format(normalized, "f")


def _expected_arithmetic_result(goal: str) -> str:
    expression = _extract_arithmetic_expression(goal)
    return _evaluate_arithmetic_expression(expression) if expression else ""


def _snapshot_has_editable_control(snapshot: UIASnapshot) -> bool:
    return any(control.supports_value_input for control in snapshot.controls)


@dataclass
class ActionExecutionRecord:
    index: int
    op: str
    action: dict[str, Any]
    parsed_at: float
    executed_at: float
    latency_ms: float
    route: str  # api_priority | physical_input | overlay | safety | control
    result: dict[str, Any]
    ok: bool


@dataclass
class StreamRunResult:
    ok: bool
    goal: str
    model: str
    turns: int
    summary: str = ""
    aborted: bool = False
    abort_reason: str = ""
    flushed_lines: int = 0
    time_to_first_action_ms: float = 0.0
    inter_action_gaps_ms: list[float] = field(default_factory=list)
    foreground_preflight_ms: list[float] = field(default_factory=list)
    median_inter_action_gap_ms: float = 0.0
    prefix_cache_tokens: int = 0
    prompt_tokens: int = 0
    prefix_cache_hit_rate: float = 0.0
    api_priority_hits: int = 0
    physical_input_hits: int = 0
    steers_applied: int = 0
    resumed_count: int = 0
    final_control_state: str = ControlState.IDLE.value
    action_speed: str = "balanced"
    model_speed: str = "balanced"
    zero_click_teach: bool = False
    total_ms: float = 0.0
    executed: list[ActionExecutionRecord] = field(default_factory=list)
    failed_steps: list[dict[str, Any]] = field(default_factory=list)
    protocol_errors: list[str] = field(default_factory=list)
    preact_compiled_path: str = ""
    preact_compile_error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "goal": self.goal,
            "model": self.model,
            "turns": self.turns,
            "summary": self.summary,
            "aborted": self.aborted,
            "abort_reason": self.abort_reason,
            "flushed_lines": self.flushed_lines,
            "time_to_first_action_ms": round(self.time_to_first_action_ms, 2),
            "inter_action_gaps_ms": [round(g, 2) for g in self.inter_action_gaps_ms],
            "median_inter_action_gap_ms": round(self.median_inter_action_gap_ms, 2),
            "foreground_preflight_ms": [round(ms, 3) for ms in self.foreground_preflight_ms],
            "action_timings": [
                {
                    "index": record.index,
                    "op": record.op,
                    "client_sse_line_arrival_monotonic": record.parsed_at,
                    "dispatch_monotonic": record.executed_at,
                    "sse_to_dispatch_ms": round(
                        max(0.0, record.executed_at - record.parsed_at) * 1000.0,
                        3,
                    ),
                }
                for record in self.executed
            ],
            "prefix_cache_tokens": self.prefix_cache_tokens,
            "prompt_tokens": self.prompt_tokens,
            "prefix_cache_hit_rate": round(self.prefix_cache_hit_rate, 4),
            "api_priority_hits": self.api_priority_hits,
            "physical_input_hits": self.physical_input_hits,
            "steers_applied": self.steers_applied,
            "resumed_count": self.resumed_count,
            "final_control_state": self.final_control_state,
            "action_speed": self.action_speed,
            "model_speed": self.model_speed,
            "zero_click_teach": self.zero_click_teach,
            "total_ms": round(self.total_ms, 2),
            "action_count": len(self.executed),
            "failed_steps": self.failed_steps,
            "protocol_errors": self.protocol_errors,
            "preact_compiled_path": self.preact_compiled_path,
            "preact_compile_error": self.preact_compile_error,
        }


def _validate_stream_action(candidate: Any) -> dict[str, Any] | None:
    if not isinstance(candidate, dict):
        return None
    action = dict(candidate)
    op = str(action.pop("action", "") or action.get("op") or "").strip().lower()
    if op not in SUPPORTED_VERBS:
        return None
    action["op"] = op
    allowed = _ACTION_FIELDS[op] | {"op"}
    if set(action) - allowed:
        return None
    if any(field not in action for field in _REQUIRED_ACTION_FIELDS[op]):
        return None

    if op in {"focus", "switch_window"} and not (
        str(action.get("title") or "").strip() or str(action.get("process") or "").strip()
    ):
        return None
    has_id = isinstance(action.get("id"), int) and not isinstance(action.get("id"), bool) and action["id"] > 0
    has_string_id = isinstance(action.get("id"), str) and bool(action["id"].strip())
    has_reference = (
        bool(str(action.get("name") or "").strip())
        or has_id
        or has_string_id
        or bool(str(action.get("automation_id") or "").strip())
    )
    if op in {"ui_invoke", "ui_set_text"} and not has_reference:
        return None
    if op == "click":
        has_xy = "x" in action and "y" in action
        has_target = has_reference
        if not (has_xy or has_target) or ("x" in action) != ("y" in action):
            return None
    if op == "scroll" and not any(key in action for key in ("dx", "dy")):
        return None
    if op == "guide_only" and not (
        any(str(action.get(key) or "").strip() for key in ("name", "id", "automation_id"))
        or ("x" in action and "y" in action)
    ):
        return None

    if "id" in action:
        target_id = action["id"]
        if isinstance(target_id, bool) or not isinstance(target_id, (int, str)):
            return None
        if isinstance(target_id, int) and target_id <= 0:
            return None
        if isinstance(target_id, str) and (not target_id.strip() or len(target_id) > 16_384):
            return None

    string_fields = {
        key
        for key in action
        if key in {"app", "target", "title", "process", "name", "automation_id",
                   "control_type", "button", "text", "key", "label", "prompt", "result", "summary"}
    }
    if any(not isinstance(action[key], str) or len(action[key]) > 16_384 for key in string_fields):
        return None
    if "double" in action and not isinstance(action["double"], bool):
        return None
    if "keys" in action:
        keys = action["keys"]
        if not isinstance(keys, list) or not 1 <= len(keys) <= 8:
            return None
        if any(not isinstance(key, str) or not key or len(key) > 32 for key in keys):
            return None
    if "button" in action and action["button"] not in {"left", "right", "middle"}:
        return None
    if "timeout_ms" in action:
        timeout_ms = action["timeout_ms"]
        if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int) or not 1 <= timeout_ms <= 30_000:
            return None

    for key in ("x", "y", "x1", "y1", "x2", "y2", "r"):
        if key not in action:
            continue
        value = action[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            return None
        if key == "r":
            if not 0 < value <= 1:
                return None
        elif not 0 <= value <= 1:
            return None
    for key in ("dx", "dy"):
        if key in action:
            value = action[key]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                return None
            if abs(value) > 1000:
                return None
    return action


def parse_ndjson_line(line: str) -> dict[str, Any] | None:
    """Parse one completed NDJSON line into a validated action dict, or None to ignore."""
    raw = str(line or "").strip()
    if not raw or _FENCE_RE.match(raw):
        return None
    if not raw.startswith("{"):
        # Handle slight leading noise before '{'
        idx = raw.find("{")
        if idx < 0:
            return None
        raw = raw[idx:]
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return _validate_stream_action(obj)


def _parse_action_payload(raw: str) -> tuple[list[dict[str, Any]] | None, str | None]:
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return None, "invalid_json_action_payload"
    if isinstance(payload, dict) and set(payload) == {"actions"}:
        candidates = payload.get("actions")
        if not isinstance(candidates, list) or len(candidates) != 1:
            return None, "invalid_action_list"
        actions = [_validate_stream_action(candidate) for candidate in candidates]
        if any(action is None for action in actions):
            return None, "invalid_action_list_item"
        return [action for action in actions if action is not None], None
    action = _validate_stream_action(payload)
    return ([action], None) if action is not None else (None, "invalid_or_unsupported_json_action")


def _parse_native_tool_call(block: str) -> dict[str, Any] | None:
    wrapper = _TOOL_CALL_RE.fullmatch(str(block or "").strip())
    if not wrapper:
        return None
    function = _FUNCTION_CALL_RE.fullmatch(wrapper.group(1).strip())
    if not function:
        return None
    op, body = function.groups()
    parameters: dict[str, Any] = {}
    cursor = 0
    for match in _PARAMETER_RE.finditer(body):
        if body[cursor:match.start()].strip():
            return None
        name, raw_value = match.groups()
        if name in {"op", "action"} or name in parameters:
            return None
        value = raw_value.strip()
        try:
            parameters[name] = json.loads(value)
        except json.JSONDecodeError:
            parameters[name] = value
        cursor = match.end()
    if body[cursor:].strip():
        return None
    return _validate_stream_action({"op": op, **parameters})


def _match_uia_control(
    snapshot: UIASnapshot,
    *,
    name: str = "",
    target_id: int | str | None = None,
    automation_id: str = "",
    control_type: str = "",
    capability: str = "actionable",
) -> tuple[UIAControl | None, str | None, str]:
    if snapshot.blocked or snapshot.skipped_reason or not snapshot.hwnd:
        return None, "uia_snapshot_unavailable", snapshot.skipped_reason
    editable, actionable, _ = snapshot.planner_control_sections(
        max_items=PLANNER_MAX_ITEMS
    )
    capability = "editable" if capability == "editable" else "actionable"
    allowed = editable if capability == "editable" else actionable
    other = actionable if capability == "editable" else editable
    valid_ids = [str(identifier) for identifier, _ in allowed]
    hint = (
        f"Use only {capability.upper()}_CONTROLS integer id(s): "
        f"[{', '.join(valid_ids)}]. READONLY_STATE entries are not targetable."
    )
    if isinstance(target_id, int) and not isinstance(target_id, bool):
        selected = dict(allowed).get(target_id)
        if selected is None:
            if target_id in dict(other):
                return (
                    None,
                    "uia_target_not_editable" if capability == "editable" else "uia_target_not_interactive",
                    hint,
                )
            return None, "uia_target_id_not_found", hint
        if name and selected.name.casefold() != name.strip().casefold():
            return None, "uia_target_id_name_mismatch", hint
        if automation_id and selected.automation_id.casefold() != automation_id.strip().casefold():
            return None, "uia_target_id_automation_id_mismatch", hint
        if control_type and selected.control_type.casefold() != control_type.strip().casefold():
            return None, "uia_target_id_type_mismatch", hint
        return selected, None, ""

    target_name = str(name or "").strip().casefold()
    target_automation_id = str(automation_id or "").strip().casefold()
    if isinstance(target_id, str):
        if target_automation_id and target_automation_id != target_id.strip().casefold():
            return None, "uia_target_id_mismatch", hint
        target_automation_id = target_id.strip().casefold()
    target_type = str(control_type or "").strip().casefold()
    matches = [
        control
        for _, control in allowed
        if (
            (not target_automation_id or control.automation_id.casefold() == target_automation_id)
            and (not target_name or control.name.casefold() == target_name)
        )
        and (target_automation_id or target_name)
        and (not target_type or control.control_type.casefold() == target_type)
    ]
    if len(matches) != 1:
        if len(matches) > 1:
            return None, "uia_target_ambiguous", hint
        return (
            None,
            "uia_target_not_editable" if capability == "editable" else "uia_target_not_interactive",
            hint,
        )
    return matches[0], None, ""


def _iter_ndjson_from_text_chunks(
    chunks: Iterator[str], *, errors: list[str] | None = None
) -> Iterator[tuple[dict[str, Any], float]]:
    """Incrementally parse NDJSON, multiline JSON objects and allowlisted model tool markup."""
    buf = ""

    def record_error(code: str) -> None:
        if errors is not None and code not in errors and len(errors) < 16:
            errors.append(code)

    def scan_json_object(text: str, start: int) -> int | None:
        depth = 0
        in_string = False
        escaped = False
        for index in range(start, len(text)):
            char = text[index]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    return index + 1
        return None

    def drain(*, final: bool = False) -> Iterator[tuple[dict[str, Any], float]]:
        nonlocal buf
        while buf:
            buf = buf.lstrip()
            if not buf:
                return
            if buf.startswith(","):
                buf = buf[1:]
                continue
            if buf.startswith("```"):
                newline = buf.find("\n")
                if newline < 0:
                    if final:
                        buf = ""
                    return
                buf = buf[newline + 1:]
                continue
            tool_start = buf.find("<tool_call>")
            object_start = buf.find("{")
            if tool_start >= 0 and (object_start < 0 or tool_start < object_start):
                if buf[:tool_start].strip(" \r\n,"):
                    record_error("unrecognized_model_output")
                buf = buf[tool_start:]
                tool_end = buf.find("</tool_call>")
                if tool_end < 0:
                    if final:
                        record_error("unterminated_tool_call")
                        buf = ""
                    return
                end = tool_end + len("</tool_call>")
                action = _parse_native_tool_call(buf[:end])
                if action is None:
                    record_error("invalid_or_unsupported_tool_call")
                else:
                    yield action, time.monotonic()
                buf = buf[end:]
                continue

            if object_start == 0:
                end = scan_json_object(buf, 0)
                if end is None:
                    if final:
                        record_error("incomplete_json_action")
                        buf = ""
                    return
                raw = buf[:end]
                actions, parse_error = _parse_action_payload(raw)
                if actions is None:
                    record_error(parse_error or "invalid_or_unsupported_json_action")
                else:
                    for action in actions:
                        yield action, time.monotonic()
                buf = buf[end:]
                continue

            newline = buf.find("\n")
            if newline >= 0:
                line, buf = buf[:newline], buf[newline + 1:]
                if line.strip() and not _FENCE_RE.match(line.strip()):
                    record_error("unrecognized_model_output")
                continue
            if final:
                if buf.strip():
                    record_error("unrecognized_model_output")
                buf = ""
            return

    for chunk in chunks:
        if not chunk:
            continue
        buf += chunk
        yield from drain()
    yield from drain(final=True)



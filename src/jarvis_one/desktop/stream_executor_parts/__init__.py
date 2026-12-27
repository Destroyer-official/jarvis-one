"""Modular subpackage extracted from jarvis_one.desktop.stream_executor."""

from __future__ import annotations

from .action_dispatch import dispatch_action
from .action_validation import (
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
from .fsm_compiler import auto_compile_verified_run
from .overlay_actions import OVERLAY_VERBS, execute_overlay_action
from .prompts_and_schemas import (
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
from .safety_guards import _is_delete_hotkey, _is_sas_hotkey, _needs_delete_confirm

__all__ = [
    "ACTION_SPEED_PROFILES",
    "ActionExecutionRecord",
    "DEFAULT_LLAMA_SWAP_URL",
    "DEFAULT_MODEL",
    "EXECUTION_MODES",
    "FAST_BURST_MODEL",
    "MODEL_SPEED_PROFILES",
    "OVERLAY_VERBS",
    "STATIC_SYSTEM_PROMPT",
    "SUPPORTED_VERBS",
    "StreamRunResult",
    "auto_compile_verified_run",
    "dispatch_action",
    "execute_overlay_action",
    "parse_ndjson_line",
]

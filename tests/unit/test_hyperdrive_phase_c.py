"""Phase C tests: NDJSON streaming, 16 verbs, Hybrid GUI-API Priority, safety & prefix cache."""

from __future__ import annotations

import threading
import time

from jarvis_one.desktop.stream_executor import (
    STATIC_SYSTEM_PROMPT,
    SUPPORTED_VERBS,
    HyperdriveStreamExecutor,
    parse_ndjson_line,
)
from jarvis_one.desktop.win32_actuation import HumanInterruptHook, Win32Actuator


def test_16_verbs_and_static_system_prompt() -> None:
    expected = {
        "launch", "focus", "ui_invoke", "ui_set_text",
        "click", "drag", "move", "scroll",
        "type", "press", "hotkey", "paste",
        "wait_change", "ink_box", "confirm", "done",
    }
    assert expected.issubset(SUPPORTED_VERBS)
    assert len(SUPPORTED_VERBS) >= 16
    assert len(STATIC_SYSTEM_PROMPT) > 100
    assert "<untrusted_screen_data>" in STATIC_SYSTEM_PROMPT


def test_ndjson_parser_handles_fences_and_rejects_bad_verbs() -> None:
    assert parse_ndjson_line("```ndjson") is None
    assert parse_ndjson_line("```") is None
    assert parse_ndjson_line('{"op":"hack_kernel"}') is None
    parsed = parse_ndjson_line('{"op":"type","text":"42*19"}')
    assert parsed == {"op": "type", "text": "42*19"}


def test_stream_executes_lines_immediately_and_flushes_on_abort() -> None:
    hook = HumanInterruptHook()
    sent = []
    act = Win32Actuator(
        interrupt_hook=hook,
        send_input_fn=lambda batch: (sent.extend(batch), len(batch))[1],
        cursor_pos_fn=lambda: (100, 100),
        bounds_fn=lambda: (0, 0, 1920, 1080),
        glide_default_ms=0,
    )
    exec_ = HyperdriveStreamExecutor(
        actuator=act,
        interrupt_hook=hook,
        stream_fn=lambda msgs, model: (
            iter([
                '{"op":"type","text":"42*19"}\n',
                '{"op":"press","key":"enter"}\n',
                '{"op":"hotkey","keys":["ctrl","c"]}\n',
                '{"op":"done","result":"798"}\n',
            ]),
            {"cache_n": 310, "prompt_n": 40},
        ),
    )

    # Confirm system prompt at token 0 is byte-identical across turns
    m1 = exec_._build_messages("goal A", [], "screen 1")
    m2 = exec_._build_messages("goal B", ["step 1"], "screen 2")
    assert m1[0]["content"] == m2[0]["content"] == STATIC_SYSTEM_PROMPT

    res = exec_.run_stream_goal("compute 42*19", check_foreground_drift=False)
    assert res.ok is True
    assert res.summary == "798"
    assert len(res.executed) == 4
    assert res.median_inter_action_gap_ms < 150.0
    assert res.prefix_cache_hit_rate > 0.85

    # Abort mid-stream flushes remaining lines
    hook.arm_baseline((100, 100))

    def _abort_stream(msgs, model):
        def _gen():
            yield '{"op":"type","text":"a"}\n'
            hook.simulate_physical_event(kind="mouse", x=120, y=100, flags=0)
            yield '{"op":"type","text":"b"}\n'
            yield '{"op":"done","result":"should_not_run"}\n'
        return _gen(), {"cache_n": 0, "prompt_n": 10}

    exec_._stream_fn = _abort_stream
    res_ab = exec_.run_stream_goal("abort test", check_foreground_drift=False)
    assert res_ab.aborted is True
    assert res_ab.ok is False
    assert res_ab.flushed_lines >= 1
    assert all(r.op != "done" for r in res_ab.executed)


def test_delete_only_confirm_guard_enforced_synchronously() -> None:
    exec_fail_closed = HyperdriveStreamExecutor(confirm_fn=None)
    res, route = exec_fail_closed.execute_action({"op": "confirm", "prompt": "Delete temp.txt?"})
    assert res["ok"] is False and res.get("approval_required") is True
    assert route == "safety"

    # Shift+Delete hotkey requires synchronous confirmation
    res_hk, route_hk = exec_fail_closed.execute_action({"op": "hotkey", "keys": ["shift", "delete"]})
    assert res_hk["ok"] is False and res_hk.get("approval_required") is True
    assert route_hk == "safety"

    # Explicit user denial stops action
    exec_deny = HyperdriveStreamExecutor(confirm_fn=lambda _prompt: False)
    res_deny, _ = exec_deny.execute_action({"op": "confirm", "prompt": "Delete?"})
    assert res_deny["ok"] is False and res_deny.get("denied") is True

    # Shell delete payload also intercepted
    res_sh, _ = exec_fail_closed.execute_action({"op": "done", "command": "Remove-Item foo.txt"})
    assert res_sh["ok"] is False and res_sh.get("approval_required") is True

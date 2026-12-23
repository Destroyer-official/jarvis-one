"""Phase C tests: NDJSON streaming, 16 verbs, Hybrid GUI-API Priority, safety & prefix cache."""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import jarvis_one.desktop.stream_executor as stream_executor_module
from jarvis_one.desktop.stream_executor import (
    STATIC_SYSTEM_PROMPT,
    SUPPORTED_VERBS,
    HyperdriveStreamExecutor,
    parse_ndjson_line,
)
from jarvis_one.desktop.uia_delta import UIAControl, UIASnapshot
from jarvis_one.desktop.win32_actuation import HumanInterruptHook, Win32Actuator
from jarvis_one.platform.app_resolver import ResolvedApp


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
    assert "type the exact expression, then press enter" in STATIC_SYSTEM_PROMPT


def test_ndjson_parser_handles_fences_and_rejects_bad_verbs() -> None:
    assert parse_ndjson_line("```ndjson") is None
    assert parse_ndjson_line("```") is None
    assert parse_ndjson_line('{"op":"hack_kernel"}') is None
    parsed = parse_ndjson_line('{"op":"type","text":"42*19"}')
    assert parsed == {"op": "type", "text": "42*19"}


def test_stream_parser_accepts_only_valid_structured_action_lists() -> None:
    payload = json.dumps(
        {"actions": [{"op": "ui_set_text", "id": 1, "text": "JARVIS_DYNAMIC_OK_2026"}]}
    )
    parsed = list(
        stream_executor_module._iter_ndjson_from_text_chunks(
            iter(payload[index:index + 7] for index in range(0, len(payload), 7))
        )
    )
    assert [action for action, _timestamp in parsed] == [
        {"op": "ui_set_text", "id": 1, "text": "JARVIS_DYNAMIC_OK_2026"}
    ]

    errors = []
    malformed = json.dumps({"actions": [{"op": "unsafe"}]})
    assert list(
        stream_executor_module._iter_ndjson_from_text_chunks(
            iter([malformed]), errors=errors
        )
    ) == []
    assert errors == ["invalid_action_list_item"]


def test_stream_executor_defaults_to_local_planner_and_json_mode(monkeypatch) -> None:
    executor = HyperdriveStreamExecutor()
    assert executor.model == "gguf-local"
    assert HyperdriveStreamExecutor(model_speed="fast_burst").model == "gguf-lfm"

    seen_payloads = []
    content = json.dumps({"actions": [{"op": "launch", "app": "Notepad"}]})

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def raise_for_status(self):
            return None

        def iter_lines(self):
            yield "data: " + json.dumps(
                {"choices": [{"delta": {"content": content}}]}
            )
            yield "data: [DONE]"

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def stream(self, _method, _endpoint, *, json, **_kwargs):
            seen_payloads.append(json)
            return FakeResponse()

    monkeypatch.setattr(stream_executor_module.httpx, "Client", FakeClient)
    chunks = list(
        executor._stream_sse_llama_swap(
            [{"role": "user", "content": "Open the app"}],
            "gguf-local",
            stats_out={},
        )
    )
    assert "".join(chunks) == content
    response_format = seen_payloads[0]["response_format"]
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["strict"] is True
    assert response_format["json_schema"]["schema"]["properties"]["actions"]["maxItems"] == 1


def test_uia_prompt_partitions_editable_actionable_and_readonly_controls() -> None:
    snapshot = UIASnapshot(
        hwnd=7,
        title="Untitled - Notepad",
        process_name="notepad.exe",
        controls=[
            UIAControl(
                "editor",
                "Edit",
                "Text Editor",
                automation_id="15",
                value_pattern_available=True,
            ),
            UIAControl("save", "Button", "Save", automation_id="SaveButton"),
            UIAControl("display", "Text", "Display", value="798"),
            UIAControl("title", "Text", "Untitled - Notepad"),
        ],
    )
    prompt = snapshot.to_prompt_text(wrap_ring3=False)
    assert "EDITABLE_CONTROLS" in prompt
    assert 'id=1 Edit name="Text Editor"' in prompt
    assert "ACTIONABLE_CONTROLS" in prompt
    assert 'id=2 Button name="Save"' in prompt
    readonly = prompt.split("READONLY_STATE", 1)[1]
    assert '"Display is 798"' in readonly
    assert "Untitled - Notepad" in readonly
    assert "id=" not in readonly


def test_uia_integer_ids_are_operation_partitioned_with_repair_hints() -> None:
    snapshot = UIASnapshot(
        hwnd=7,
        title="Untitled - Notepad",
        process_name="notepad.exe",
        controls=[
            UIAControl(
                "editor",
                "Edit",
                "Text Editor",
                automation_id="15",
                value_pattern_available=True,
            ),
            UIAControl("save", "Button", "Save", automation_id="SaveButton"),
            UIAControl("display", "Text", "Display", value="798"),
        ],
    )

    class FakeUIA:
        def __init__(self):
            self.set_value_calls = []
            self.invoke_calls = []

        def snapshot_foreground(self):
            return snapshot

        def set_value(self, text, **kwargs):
            self.set_value_calls.append((text, kwargs))
            return {"ok": True}

        def invoke(self, **kwargs):
            self.invoke_calls.append(kwargs)
            return {"ok": True}

    uia = FakeUIA()
    executor = HyperdriveStreamExecutor(uia=uia)
    result, _route = executor.execute_action(
        {"op": "ui_set_text", "id": 1, "text": "JARVIS_DYNAMIC_OK_2026"},
        planner_snapshot=snapshot,
        target_hwnd=snapshot.hwnd,
    )
    assert result["ok"] is True
    assert uia.set_value_calls[0][1]["raise_window"] is False
    assert uia.set_value_calls[0][1]["automation_id"] == "15"

    result, _route = executor.execute_action(
        {"op": "ui_set_text", "id": 2, "text": "wrong target"},
        planner_snapshot=snapshot,
        target_hwnd=snapshot.hwnd,
    )
    assert result["error"] == "uia_target_not_editable"
    assert "EDITABLE_CONTROLS integer id(s): [1]" in result["detail"]
    assert len(uia.set_value_calls) == 1

    result, _route = executor.execute_action(
        {"op": "ui_invoke", "id": 3},
        planner_snapshot=snapshot,
        target_hwnd=snapshot.hwnd,
    )
    assert result["error"] == "uia_target_id_not_found"
    assert "ACTIONABLE_CONTROLS integer id(s): [2]" in result["detail"]
    assert uia.invoke_calls == []

    result, _route = executor.execute_action(
        {"op": "ui_invoke", "id": 2},
        planner_snapshot=snapshot,
        target_hwnd=snapshot.hwnd,
    )
    assert result["ok"] is True
    assert uia.invoke_calls[0]["automation_id"] == "SaveButton"


def test_stream_parser_handles_native_tool_markup_and_multiline_json() -> None:
    markup = (
        "<tool_call>\n"
        "<function=launch>\n"
        "<parameter=app>\n"
        "Microsoft Calculator\n"
        "</parameter>\n"
        "</function>\n"
        "</tool_call>"
    )
    chunks = iter(markup[index:index + 5] for index in range(0, len(markup), 5))
    parsed_markup = list(stream_executor_module._iter_ndjson_from_text_chunks(chunks))
    assert [action for action, _timestamp in parsed_markup] == [
        {"op": "launch", "app": "Microsoft Calculator"}
    ]

    pretty_json = (
        '{\n"op": "press",\n"key": "3"\n},\n'
        '{\n"op": "press",\n"key": "7"\n}'
    )
    parsed_json = list(
        stream_executor_module._iter_ndjson_from_text_chunks(iter([pretty_json]))
    )
    assert [action for action, _timestamp in parsed_json] == [
        {"op": "press", "key": "3"},
        {"op": "press", "key": "7"},
    ]


def test_stream_parser_rejects_unsafe_or_malformed_actions() -> None:
    assert parse_ndjson_line('{"op":"click","x":0.5,"y":0.5,"hwnd":12}') is None
    assert parse_ndjson_line('{"op":"click","x":1.5,"y":0.5}') is None
    errors = []
    parsed = list(
        stream_executor_module._iter_ndjson_from_text_chunks(
            iter(['<tool_call><function=system.shell></function></tool_call>']),
            errors=errors,
        )
    )
    assert parsed == []
    assert errors == ["invalid_or_unsupported_tool_call"]


def test_stream_reports_invalid_model_protocol_without_claiming_success() -> None:
    executor = HyperdriveStreamExecutor(
        stream_fn=lambda _msgs, _model: (
            iter(["<tool_call><function=system.shell></function></tool_call>"]),
            {},
        ),
    )
    executor.uia.snapshot_foreground = lambda: UIASnapshot(
        hwnd=1,
        title="Calculator",
        process_name="calculator.exe",
        controls=[UIAControl(key="display", control_type="Text", name="Display", value="0")],
    )

    result = executor.run_stream_goal("Calculate 37+26", check_foreground_drift=False)

    assert result.ok is False
    assert result.failed_steps[0]["error"] == "invalid_action_stream"
    assert result.protocol_errors == ["invalid_or_unsupported_tool_call"]


def test_stream_stops_after_mixed_valid_and_invalid_model_output() -> None:
    executor = HyperdriveStreamExecutor(
        stream_fn=lambda _msgs, _model: (
            iter(
                [
                    '{"op":"press","key":"1"}\n',
                    "<tool_call><function=system.shell></function></tool_call>",
                ]
            ),
            {},
        ),
    )
    executor.uia.snapshot_foreground = lambda: UIASnapshot(
        hwnd=1,
        title="Calculator",
        process_name="calculator.exe",
        controls=[UIAControl(key="display", control_type="Text", name="Display", value="0")],
    )
    executor.execute_action = lambda _action, **_kwargs: ({"ok": True}, "physical_input")

    result = executor.run_stream_goal("Press 1", max_turns=1, check_foreground_drift=False)

    assert result.executed[0].op == "press"
    assert result.failed_steps[-1]["error"] == "invalid_action_stream_after_dispatch"
    assert result.ok is False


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
    snapshots = [
        UIASnapshot(
            hwnd=1,
            title="Calculator",
            process_name="calculator.exe",
            controls=[UIAControl(key="display", control_type="Text", name="Display", value="0")],
        ),
        UIASnapshot(
            hwnd=1,
            title="Calculator",
            process_name="calculator.exe",
            controls=[UIAControl(key="display", control_type="Text", name="Display", value="798")],
        ),
    ]
    stream_calls = []

    def emit_actions(msgs, _model):
        stream_calls.append(msgs)
        if len(stream_calls) == 1:
            lines = [
                '{"op":"type","text":"42*19"}\n',
                '{"op":"press","key":"enter"}\n',
                '{"op":"hotkey","keys":["ctrl","c"]}\n',
                '{"op":"done","result":"798"}\n',
            ]
        else:
            lines = ['{"op":"done","result":"798"}\n']
        return iter(lines), {"cache_n": 310, "prompt_n": 40}

    exec_ = HyperdriveStreamExecutor(
        actuator=act,
        interrupt_hook=hook,
        stream_fn=emit_actions,
    )
    exec_.uia.snapshot_foreground = lambda **_kwargs: snapshots.pop(0)

    # Confirm system prompt at token 0 is byte-identical across turns
    m1 = exec_._build_messages("goal A", [], "screen 1")
    m2 = exec_._build_messages("goal B", ["step 1"], "screen 2")
    assert m1[0]["content"] == m2[0]["content"] == STATIC_SYSTEM_PROMPT

    res = exec_.run_stream_goal("compute 42*19", check_foreground_drift=False)
    assert res.ok is True
    assert res.summary == "798"
    assert len(res.executed) == 4
    assert res.turns == 2
    assert 'READONLY_STATE (observe only; never target; no ids):\n  "Display is 0"' in stream_calls[0][1]["content"]
    assert 'READONLY_STATE (observe only; never target; no ids):\n  "Display is 798"' in stream_calls[1][1]["content"]
    assert res.median_inter_action_gap_ms < 150.0
    assert res.prefix_cache_hit_rate > 0.85
    timings = res.to_dict()["action_timings"]
    assert len(timings) == len(res.executed)
    assert all(timing["sse_to_dispatch_ms"] >= 0.0 for timing in timings)

    # Abort mid-stream flushes remaining lines
    hook.arm_baseline((100, 100))
    exec_.uia.snapshot_foreground = lambda **_kwargs: UIASnapshot(
        hwnd=1,
        title="Calculator",
        process_name="calculator.exe",
        controls=[UIAControl(key="display", control_type="Text", name="Display", value="798")],
    )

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


def test_stream_fails_closed_when_post_action_snapshot_is_unavailable(monkeypatch) -> None:
    executor = HyperdriveStreamExecutor(
        stream_fn=lambda _msgs, _model: (
            iter(['{"op":"type","text":"37+26"}\n', '{"op":"done","result":"63"}\n']),
            {},
        ),
    )
    snapshots = iter(
        [
            UIASnapshot(
                hwnd=1,
                title="Calculator",
                process_name="calculator.exe",
                controls=[UIAControl(key="display", control_type="Text", name="Display", value="0")],
            ),
            UIASnapshot(
                hwnd=1,
                title="",
                process_name="calculator.exe",
                blocked=True,
                skipped_reason="privacy_blinder",
            ),
        ]
    )
    executor.uia.snapshot_foreground = lambda **_kwargs: next(snapshots)
    monkeypatch.setattr(
        executor,
        "execute_action",
        lambda _action, **_kwargs: ({"ok": True}, "physical_input"),
    )

    result = executor.run_stream_goal("Calculate 37+26", check_foreground_drift=False)

    assert result.ok is False
    assert all(record.op != "done" for record in result.executed)
    assert result.failed_steps[0]["error"] == "post_action_observation_unavailable"


def test_partial_input_dispatch_is_recorded_as_failed_action() -> None:
    responses = iter(['{"op":"type","text":"x"}\n', ""])

    def partial_dispatch(batch):
        return len(batch) - 1 if len(batch) > 1 else len(batch)

    executor = HyperdriveStreamExecutor(
        actuator=Win32Actuator(send_input_fn=partial_dispatch),
        stream_fn=lambda _msgs, _model: (iter([next(responses)]), {}),
    )

    result = executor.run_stream_goal("type x", check_foreground_drift=False)

    assert result.ok is False
    assert len(result.executed) == 1
    assert result.executed[0].ok is False
    assert result.executed[0].result["error"] == "input_dispatch_incomplete"
    assert result.executed[0].result["requested"] == 2
    assert result.executed[0].result["sent"] == 1


def test_done_without_any_action_cannot_claim_desktop_success() -> None:
    executor = HyperdriveStreamExecutor(
        stream_fn=lambda _msgs, _model: (iter(['{"op":"done","result":"Calculated 37+26=63"}\n']), {}),
    )

    result = executor.run_stream_goal("Type 37 + 26 in Calculator", check_foreground_drift=False)

    assert result.ok is False
    assert result.summary == ""
    assert result.failed_steps[0]["error"] == "completion_without_actions"
    assert result.executed[0].ok is False


def test_launch_is_successful_only_after_matching_window_is_focused(monkeypatch) -> None:
    monkeypatch.setattr(stream_executor_module, "IS_WINDOWS", True)
    monkeypatch.setattr(stream_executor_module.subprocess, "Popen", lambda *_args, **_kwargs: None)
    focus_calls = []
    monkeypatch.setattr(
        stream_executor_module,
        "focus_window_native",
        lambda **kwargs: (
            focus_calls.append(kwargs) or {"ok": True, "hwnd": 123, "title": "Calculator"}
        ),
    )

    result = stream_executor_module.launch_resolved_app(
        ResolvedApp(name="Calculator", target="calc.exe", kind="exe", source="test")
    )

    assert result["ok"] is True
    assert result["hwnd"] == 123
    assert focus_calls == [{"title": "Calculator", "wait_ms": 2500}]

    monkeypatch.setattr(
        stream_executor_module,
        "focus_window_native",
        lambda **_kwargs: {"ok": False, "error": "no_window_matching"},
    )
    not_ready = stream_executor_module.launch_resolved_app(
        ResolvedApp(name="Calculator", target="calc.exe", kind="exe", source="test")
    )
    assert not_ready["ok"] is False
    assert not_ready["error"] == "app_window_not_ready"


def test_uwp_launch_waits_for_enabled_interactive_uia_child(monkeypatch) -> None:
    snapshots = [
        UIASnapshot(hwnd=321, title="Calculator", process_name="ApplicationFrameHost.exe"),
        UIASnapshot(
            hwnd=321,
            title="Calculator",
            process_name="ApplicationFrameHost.exe",
            controls=[
                UIAControl(
                    key="disabled",
                    control_type="Button",
                    name="7",
                    enabled=False,
                )
            ],
        ),
        UIASnapshot(
            hwnd=321,
            title="Calculator",
            process_name="ApplicationFrameHost.exe",
            controls=[
                UIAControl(
                    key="result",
                    control_type="Text",
                    name="Display is",
                    automation_id="CalculatorResults",
                    value="0",
                    enabled=True,
                )
            ],
        ),
    ]

    class FakeUIA:
        invalidated = []

        def invalidate_cache(self, hwnd=None):
            self.invalidated.append(hwnd)

        def snapshot_foreground(self, *, hwnd, app):
            assert hwnd == 321
            assert app == "Calculator"
            return snapshots.pop(0)

    monkeypatch.setattr(
        stream_executor_module,
        "launch_resolved_app",
        lambda _resolved: {"ok": True, "app": "Calculator", "kind": "uwp", "hwnd": 321},
    )
    executor = HyperdriveStreamExecutor(uia=FakeUIA())
    executor._app_resolver = SimpleNamespace(
        resolve=lambda _query: ResolvedApp(
            name="Calculator",
            target="Microsoft.WindowsCalculator_8wekyb3d8bbwe!App",
            kind="uwp",
            source="test",
        )
    )

    result, route = executor.execute_action({"op": "launch", "app": "Calculator"})

    assert route == "api_priority"
    assert result["ok"] is True
    assert result["uia_ready"] is True
    assert result["ready_control"]["automation_id"] == "CalculatorResults"
    assert executor.uia.invalidated == [321, 321, 321]


def test_uwp_launch_fails_closed_without_interactive_child(monkeypatch) -> None:
    class FakeUIA:
        def invalidate_cache(self, _hwnd=None):
            pass

        def snapshot_foreground(self, *, hwnd, app):
            return UIASnapshot(
                hwnd=hwnd,
                title=app,
                process_name="ApplicationFrameHost.exe",
                controls=[UIAControl(key="root", control_type="Window", name=app)],
            )

    monkeypatch.setattr(stream_executor_module, "_UWP_LAUNCH_READY_TIMEOUT_S", 0.0)
    monkeypatch.setattr(
        stream_executor_module,
        "launch_resolved_app",
        lambda _resolved: {"ok": True, "app": "Calculator", "kind": "uwp", "hwnd": 321},
    )
    executor = HyperdriveStreamExecutor(uia=FakeUIA())
    executor._app_resolver = SimpleNamespace(
        resolve=lambda _query: ResolvedApp(
            name="Calculator",
            target="Microsoft.WindowsCalculator_8wekyb3d8bbwe!App",
            kind="uwp",
            source="test",
        )
    )

    result, _route = executor.execute_action({"op": "launch", "app": "Calculator"})

    assert result["ok"] is False
    assert result["error"] == "app_uia_not_ready"


def test_foreground_drift_fails_closed_without_a_running_human_hook(monkeypatch) -> None:
    monkeypatch.setattr(stream_executor_module, "IS_WINDOWS", True)
    class FailedHook:
        is_running = False
        is_paused = False
        is_hard_stopped = False
        last_abort = None
        on_abort = None
        hook_error = "hook install failed"

        def __init__(self) -> None:
            event = SimpleNamespace(is_set=lambda: False, clear=lambda: None, set=lambda: None)
            self.abort_event = event
            self.hard_stop_event = event

        def start(self) -> bool:
            return False

        def arm_baseline(self) -> None:
            pass

        def disarm(self) -> None:
            pass

    foreground_states = iter(
        [
            (10, "Old Window", "old.exe"),
            (20, "Calculator", "calculator.exe"),
            (30, "Other Window", "other.exe"),
            (30, "Other Window", "other.exe"),
        ]
    )
    monkeypatch.setattr(
        stream_executor_module,
        "get_foreground_window_info",
        lambda: next(foreground_states),
    )
    monkeypatch.setattr(stream_executor_module, "_get_foreground_hwnd", lambda: 30)
    executed_ops = []
    stream_turn = 0

    def emit_actions(_msgs, _model, **_kwargs):
        nonlocal stream_turn
        stream_turn += 1
        if stream_turn == 1:
            lines = [
                '{"op":"launch","app":"Calculator"}\n',
                '{"op":"type","text":"37+26"}\n',
                '{"op":"done","result":"63"}\n',
            ]
        else:
            lines = ['{"op":"type","text":"37+26"}\n']
        return iter(lines)

    executor = HyperdriveStreamExecutor(interrupt_hook=FailedHook())
    monkeypatch.setattr(executor, "_stream_sse_llama_swap", emit_actions)
    executor.uia.snapshot_foreground = lambda **_kwargs: UIASnapshot(
        hwnd=20,
        title="Calculator",
        process_name="calculator.exe",
        controls=[
            UIAControl(
                key="display",
                control_type="Text",
                name="Display",
                value="0",
            )
        ],
    )

    def successful_action(action, **_kwargs):
        executed_ops.append(action["op"])
        if action["op"] == "launch":
            return {"ok": True}, "api_priority"
        return {"ok": True}, "physical_input"

    monkeypatch.setattr(executor, "execute_action", successful_action)

    result = executor.run_stream_goal("Calculate 37+26", check_foreground_drift=True)

    assert executed_ops == ["launch"]
    assert result.ok is False
    assert result.failed_steps[0]["error"] == "human_input_monitor_unavailable"
    assert result.foreground_preflight_ms == []


def test_passive_focus_drift_refocuses_when_human_hook_is_clear(monkeypatch) -> None:
    monkeypatch.setattr(stream_executor_module, "IS_WINDOWS", True)
    class FakeHook:
        is_running = True
        is_paused = False
        is_hard_stopped = False
        last_abort = None
        on_abort = None

        def __init__(self) -> None:
            self.abort_event = SimpleNamespace(is_set=lambda: False)
            self.hard_stop_event = SimpleNamespace(is_set=lambda: False)

        def arm_baseline(self) -> None:
            pass

        def disarm(self) -> None:
            pass

    hwnds = iter([30, 20])
    foreground_info = iter(
        [
            (20, "Calculator", "calculator.exe"),
            (30, "Other Window", "other.exe"),
        ]
    )
    focused = []
    sent = []
    monkeypatch.setattr(stream_executor_module, "_get_foreground_hwnd", lambda: next(hwnds))
    monkeypatch.setattr(
        stream_executor_module,
        "get_foreground_window_info",
        lambda: next(foreground_info, (20, "Calculator", "calculator.exe")),
    )
    monkeypatch.setattr(
        stream_executor_module,
        "focus_window_native",
        lambda *, hwnd, wait_ms: focused.append((hwnd, wait_ms)) or {"ok": True},
    )

    stream_turn = 0

    def emit_actions(_msgs, _turn_model, **_kwargs):
        nonlocal stream_turn
        stream_turn += 1
        lines = (
            ['{"op":"type","text":"safe"}\n']
            if stream_turn == 1
            else ['{"op":"done","result":"verified"}\n']
        )
        return iter(lines)

    hook = FakeHook()
    executor = HyperdriveStreamExecutor(
        actuator=Win32Actuator(
            interrupt_hook=hook,
            send_input_fn=lambda batch: (sent.extend(batch), len(batch))[1],
        ),
        interrupt_hook=hook,
    )
    monkeypatch.setattr(executor, "_stream_sse_llama_swap", emit_actions)
    executor.uia.snapshot_foreground = lambda **_kwargs: UIASnapshot(
        hwnd=20,
        title="Calculator",
        process_name="calculator.exe",
        controls=[UIAControl("display", "Text", "Display", value="0")],
    )

    result = executor.run_stream_goal("Type safely", check_foreground_drift=True)

    assert result.ok is True
    assert focused == [(20, 500)]
    assert sent


def test_live_physical_input_fails_closed_if_hook_cannot_start(monkeypatch) -> None:
    class FailedHook:
        is_running = False
        is_paused = False
        is_hard_stopped = False
        last_abort = None
        on_abort = None
        hook_error = "hook install failed"

        def __init__(self) -> None:
            event = SimpleNamespace(is_set=lambda: False, clear=lambda: None, set=lambda: None)
            self.abort_event = event
            self.hard_stop_event = event
            self.start_calls = 0

        def start(self) -> bool:
            self.start_calls += 1
            return False

        def arm_baseline(self) -> None:
            pass

        def disarm(self) -> None:
            pass

    sent = []
    hook = FailedHook()
    executor = HyperdriveStreamExecutor(
        interrupt_hook=hook,
        actuator=Win32Actuator(
            interrupt_hook=hook,
            send_input_fn=lambda batch: (sent.extend(batch), len(batch))[1],
        ),
    )
    executor.uia.snapshot_foreground = lambda **_kwargs: UIASnapshot(
        hwnd=20,
        title="Calculator",
        process_name="calculator.exe",
        controls=[UIAControl("display", "Text", "Display", value="0")],
    )
    monkeypatch.setattr(stream_executor_module, "IS_WINDOWS", True)
    monkeypatch.setattr(
        stream_executor_module,
        "get_foreground_window_info",
        lambda: (20, "Calculator", "calculator.exe"),
    )
    monkeypatch.setattr(
        executor,
        "_stream_sse_llama_swap",
        lambda *_args, **_kwargs: iter(['{"op":"type","text":"unsafe"}\n']),
    )

    result = executor.run_stream_goal("Type safely")

    assert hook.start_calls == 1
    assert result.ok is False
    assert result.failed_steps[0]["error"] == "human_input_monitor_unavailable"
    assert result.failed_steps[0]["detail"] == "hook install failed"
    assert sent == []


def test_uwp_same_title_window_does_not_replace_live_target(monkeypatch) -> None:
    monkeypatch.setattr(stream_executor_module, "IS_WINDOWS", True)
    class FakeHook:
        is_running = True
        is_paused = False
        is_hard_stopped = False
        last_abort = None
        on_abort = None

        def __init__(self) -> None:
            self.abort_event = SimpleNamespace(is_set=lambda: False)
            self.hard_stop_event = SimpleNamespace(is_set=lambda: False)

        def arm_baseline(self) -> None:
            pass

        def disarm(self) -> None:
            pass

    foreground_states = iter(
        [
            (10, "Calculator", "applicationframehost.exe"),
            (20, "Calculator", "applicationframehost.exe"),
        ]
    )
    monkeypatch.setattr(
        stream_executor_module,
        "get_foreground_window_info",
        lambda: next(foreground_states),
    )
    hwnds = iter([20, 10])
    monkeypatch.setattr(stream_executor_module, "_get_foreground_hwnd", lambda: next(hwnds))
    monkeypatch.setattr(stream_executor_module, "_is_window_alive", lambda hwnd: hwnd == 10)
    focused = []
    monkeypatch.setattr(
        stream_executor_module,
        "focus_window_native",
        lambda *, hwnd, wait_ms: focused.append((hwnd, wait_ms)) or {"ok": True},
    )
    dispatched_targets = []
    hook = FakeHook()
    executor = HyperdriveStreamExecutor(interrupt_hook=hook)
    monkeypatch.setattr(
        executor,
        "_stream_sse_llama_swap",
        lambda *_args, **_kwargs: iter(['{"op":"press","key":"1"}\n']),
    )
    executor.uia.snapshot_foreground = lambda **_kwargs: UIASnapshot(
        hwnd=10,
        title="Calculator",
        process_name="applicationframehost.exe",
        controls=[UIAControl(key="display", control_type="Text", name="Display", value="0")],
    )
    monkeypatch.setattr(
        executor,
        "execute_action",
        lambda _action, **kwargs: (
            dispatched_targets.append(kwargs.get("target_hwnd")) or {"ok": True},
            "physical_input",
        ),
    )

    result = executor.run_stream_goal("Press 1 in Calculator", max_turns=1)

    assert result.executed[0].op == "press"
    assert focused == [(10, 500)]
    assert dispatched_targets == [10]
    assert not any(step.get("error", "").startswith("foreground_drift:") for step in result.failed_steps)
    assert stream_executor_module._same_foreground_target(
        10,
        20,
        "Calculator",
        "Calculator",
        "applicationframehost.exe",
        "applicationframehost.exe",
    )
    assert not stream_executor_module._same_foreground_target(
        10,
        20,
        "Calculator",
        "Settings",
        "applicationframehost.exe",
        "applicationframehost.exe",
    )
    assert not stream_executor_module._same_foreground_target(
        10,
        20,
        "same document",
        "same document",
        "code.exe",
        "code.exe",
    )


def test_focus_window_native_allows_foreground_activation(monkeypatch) -> None:
    allow_calls = []

    class FakeWin32Gui:
        @staticmethod
        def IsIconic(_hwnd):
            return False

        @staticmethod
        def GetForegroundWindow():
            return 10

        @staticmethod
        def GetWindowText(_hwnd):
            return "Calculator"

        @staticmethod
        def BringWindowToTop(_hwnd):
            return None

        @staticmethod
        def SetForegroundWindow(_hwnd):
            return None

    class FakeUser32:
        @staticmethod
        def AllowSetForegroundWindow(pid):
            allow_calls.append(pid)
            return 1

        @staticmethod
        def GetWindowThreadProcessId(_hwnd, _pid_ptr):
            return 2

        @staticmethod
        def AttachThreadInput(_current, _foreground, _attach):
            return 1

    class FakeKernel32:
        @staticmethod
        def GetCurrentThreadId():
            return 1

    monkeypatch.setitem(
        sys.modules,
        "win32gui",
        FakeWin32Gui,
    )
    monkeypatch.setitem(
        sys.modules,
        "win32con",
        SimpleNamespace(SW_RESTORE=9),
    )
    monkeypatch.setitem(
        sys.modules,
        "win32process",
        SimpleNamespace(
            GetWindowThreadProcessId=lambda _hwnd: (1, 10),
        ),
    )
    monkeypatch.setattr(
        stream_executor_module.ctypes,
        "windll",
        SimpleNamespace(
            user32=FakeUser32(),
            kernel32=FakeKernel32(),
        ),
        raising=False,
    )
    monkeypatch.setattr(stream_executor_module, "IS_WINDOWS", True)

    result = stream_executor_module.focus_window_native(hwnd=10, wait_ms=500)

    assert result["ok"] is True
    assert allow_calls == [0xFFFFFFFF]


def test_uwp_handle_recreation_updates_target_only_when_old_hwnd_is_gone(monkeypatch) -> None:
    monkeypatch.setattr(stream_executor_module, "IS_WINDOWS", True)
    class FakeHook:
        is_running = True
        is_paused = False
        is_hard_stopped = False
        last_abort = None
        on_abort = None

        def __init__(self) -> None:
            self.abort_event = SimpleNamespace(is_set=lambda: False)
            self.hard_stop_event = SimpleNamespace(is_set=lambda: False)

        def arm_baseline(self) -> None:
            pass

        def disarm(self) -> None:
            pass

    foreground_states = iter(
        [
            (10, "Calculator", "applicationframehost.exe"),
            (20, "Calculator", "applicationframehost.exe"),
        ]
    )
    monkeypatch.setattr(
        stream_executor_module,
        "get_foreground_window_info",
        lambda: next(foreground_states),
    )
    monkeypatch.setattr(stream_executor_module, "_get_foreground_hwnd", lambda: 20)
    monkeypatch.setattr(stream_executor_module, "_is_window_alive", lambda _hwnd: False)
    dispatched_targets = []
    hook = FakeHook()
    executor = HyperdriveStreamExecutor(interrupt_hook=hook)
    monkeypatch.setattr(
        executor,
        "_stream_sse_llama_swap",
        lambda *_args, **_kwargs: iter(['{"op":"press","key":"1"}\n']),
    )
    executor.uia.snapshot_foreground = lambda **_kwargs: UIASnapshot(
        hwnd=10,
        title="Calculator",
        process_name="applicationframehost.exe",
        controls=[UIAControl(key="display", control_type="Text", name="Display", value="0")],
    )
    monkeypatch.setattr(
        executor,
        "execute_action",
        lambda _action, **kwargs: (
            dispatched_targets.append(kwargs.get("target_hwnd")) or {"ok": True},
            "physical_input",
        ),
    )

    result = executor.run_stream_goal("Press 1 in Calculator", max_turns=1)

    assert result.executed[0].op == "press"
    assert dispatched_targets == [20]
    assert not any(step.get("error", "").startswith("foreground_drift:") for step in result.failed_steps)


def test_ui_invoke_rejects_static_text_and_requires_unique_enabled_control() -> None:
    class FakeUIA:
        def __init__(self, control):
            self.control = control
            self.invoke_calls = 0

        def snapshot_foreground(self):
            return UIASnapshot(
                hwnd=1,
                title="Calculator",
                process_name="applicationframehost.exe",
                controls=[self.control],
            )

        def invoke(
            self,
            *,
            name="",
            automation_id="",
            control_type="",
            hwnd=None,
            raise_window=False,
            allow_vscode=False,
        ):
            self.invoke_calls += 1
            return {"ok": True}

    text_ui = FakeUIA(UIAControl(key="app_name", control_type="Text", name="Calculator"))
    executor = HyperdriveStreamExecutor(uia=text_ui)
    result, _route = executor.execute_action({"op": "ui_invoke", "name": "Calculator"})
    assert result["error"] == "uia_target_not_interactive"
    assert text_ui.invoke_calls == 0

    button_ui = FakeUIA(UIAControl(key="button", control_type="Button", name="Equals"))
    executor = HyperdriveStreamExecutor(uia=button_ui)
    result, _route = executor.execute_action({"op": "ui_invoke", "name": "Equals"})
    assert result["ok"] is True
    assert button_ui.invoke_calls == 1


def test_ui_invoke_rejects_snapshot_target_hwnd_mismatch(monkeypatch) -> None:
    foreground_states = iter(
        [
            (10, "ChatGPT", "chatgpt.exe"),
            (10, "ChatGPT", "chatgpt.exe"),
            (20, "Calculator", "applicationframehost.exe"),
        ]
    )
    monkeypatch.setattr(
        stream_executor_module,
        "get_foreground_window_info",
        lambda: next(foreground_states),
    )
    stream_turn = 0

    def emit_actions(_messages, _model, **_kwargs):
        nonlocal stream_turn
        stream_turn += 1
        lines = (
            ['{"op":"launch","app":"ChatGPT"}\n']
            if stream_turn == 1
            else ['{"op":"ui_invoke","id":1}\n']
        )
        return iter(lines)

    executor = HyperdriveStreamExecutor()
    monkeypatch.setattr(executor, "_stream_sse_llama_swap", emit_actions)
    snapshots = iter(
        [
            UIASnapshot(
                hwnd=10,
                title="ChatGPT",
                process_name="chatgpt.exe",
                controls=[],
            ),
            UIASnapshot(
                hwnd=20,
                title="Calculator",
                process_name="applicationframehost.exe",
                controls=[
                    UIAControl(
                        key="button",
                        control_type="Button",
                        name="One",
                        automation_id="num1Button",
                    )
                ],
            ),
        ]
    )
    executor.uia.snapshot_foreground = lambda **_kwargs: next(snapshots)

    def execute(action, **_kwargs):
        if action["op"] == "launch":
            return {"ok": True, "hwnd": 10}, "api_priority"
        return {"ok": True}, "api_priority"

    executor.execute_action = execute

    result = executor.run_stream_goal(
        "Open Calculator",
        check_foreground_drift=False,
        max_turns=2,
    )

    assert result.ok is False
    assert result.failed_steps[0]["error"] == "uia_snapshot_target_mismatch"


def test_arithmetic_goal_corrects_ui_invoke_to_type_and_enter(monkeypatch) -> None:
    monkeypatch.setattr(stream_executor_module, "IS_WINDOWS", False)
    monkeypatch.setattr(
        stream_executor_module,
        "get_foreground_window_info",
        lambda: (10, "Calculator", "applicationframehost.exe"),
    )
    executor = HyperdriveStreamExecutor()
    monkeypatch.setattr(
        executor,
        "_stream_sse_llama_swap",
        lambda *_args, **_kwargs: iter(['{"op":"ui_invoke","id":20}\n']),
    )
    executor.uia.snapshot_foreground = lambda **_kwargs: UIASnapshot(
        hwnd=10,
        title="Calculator",
        process_name="applicationframehost.exe",
        controls=[
            UIAControl(
                key="equals",
                control_type="Button",
                name="Equals",
                automation_id="equalButton",
            )
        ],
    )
    dispatched = []

    def execute(action, **_kwargs):
        dispatched.append(dict(action))
        return {"ok": True}, "physical_input"

    executor.execute_action = execute

    result = executor.run_stream_goal(
        "Open Calculator, compute 37 + 26, and verify the result",
        check_foreground_drift=False,
        max_turns=1,
    )

    assert [record.op for record in result.executed] == ["press", "type", "press"]
    assert dispatched == [
        {"op": "press", "key": "escape"},
        {"op": "type", "text": "37+26"},
        {"op": "press", "key": "enter"},
    ]


def test_arithmetic_goal_corrects_done_without_actions(monkeypatch) -> None:
    monkeypatch.setattr(stream_executor_module, "IS_WINDOWS", False)
    monkeypatch.setattr(
        stream_executor_module,
        "get_foreground_window_info",
        lambda: (10, "Calculator", "applicationframehost.exe"),
    )
    executor = HyperdriveStreamExecutor()
    monkeypatch.setattr(
        executor,
        "_stream_sse_llama_swap",
        lambda *_args, **_kwargs: iter(
            ['{"op":"done","result":"Calculation 37+26 verified as 63"}\n']
        ),
    )
    executor.uia.snapshot_foreground = lambda **_kwargs: UIASnapshot(
        hwnd=10,
        title="Calculator",
        process_name="applicationframehost.exe",
        controls=[
            UIAControl(
                key="equals",
                control_type="Button",
                name="Equals",
                automation_id="equalButton",
            )
        ],
    )
    dispatched = []

    def execute(action, **_kwargs):
        dispatched.append(dict(action))
        return {"ok": True}, "physical_input"

    executor.execute_action = execute

    result = executor.run_stream_goal(
        "Open Calculator, compute 37 + 26, and verify the result",
        check_foreground_drift=False,
        max_turns=1,
    )

    assert [record.op for record in result.executed] == ["press", "type", "press"]
    assert dispatched == [
        {"op": "press", "key": "escape"},
        {"op": "type", "text": "37+26"},
        {"op": "press", "key": "enter"},
    ]


def test_numeric_done_claim_requires_matching_readonly_result() -> None:
    snapshot = UIASnapshot(
        hwnd=1,
        title="Calculator",
        process_name="applicationframehost.exe",
        controls=[
            UIAControl(
                key="expression",
                control_type="Text",
                name="Expression is 37 + 26=",
                automation_id="CalculatorExpression",
            ),
            UIAControl(
                key="result",
                control_type="Text",
                name="Display is 74",
                automation_id="CalculatorResults",
            ),
        ],
    )
    hook = HumanInterruptHook()
    actuator = Win32Actuator(
        interrupt_hook=hook,
        send_input_fn=lambda events: len(events),
        cursor_pos_fn=lambda: (100, 100),
        bounds_fn=lambda: (0, 0, 1920, 1080),
        glide_default_ms=0,
    )

    class FakeUIA:
        def snapshot_foreground(self, **_kwargs):
            return snapshot

        def invalidate_cache(self, **_kwargs):
            return None

    executor = HyperdriveStreamExecutor(
        actuator=actuator,
        interrupt_hook=hook,
        uia=FakeUIA(),
        stream_fn=lambda _messages, _model: (
            iter(['{"op":"done","result":"Calculated 37 + 26 = 63"}\n']),
            {},
        ),
    )
    result = executor.run_stream_goal(
        "Compute 37 + 26 and verify the result",
        initial_actions=[{"op": "type", "text": "37+26"}],
        check_foreground_drift=False,
        max_turns=2,
    )

    assert result.ok is False
    assert result.failed_steps[-1]["error"] == "completion_result_not_observed"
    assert result.summary == ""


def test_ui_set_text_rejects_non_editable_targets() -> None:
    class FakeUIA:
        def __init__(self, control):
            self.control = control
            self.set_value_calls = []

        def snapshot_foreground(self):
            return UIASnapshot(
                hwnd=1,
                title="Calculator",
                process_name="applicationframehost.exe",
                controls=[self.control],
            )

        def set_value(self, text, **kwargs):
            self.set_value_calls.append((text, kwargs))
            return {"ok": True}

    text_ui = FakeUIA(UIAControl(key="result", control_type="Text", name="Display is 63"))
    executor = HyperdriveStreamExecutor(uia=text_ui)
    result, _route = executor.execute_action(
        {"op": "ui_set_text", "name": "Display is 63", "text": "999"}
    )
    assert result["error"] == "uia_target_not_editable"
    assert text_ui.set_value_calls == []

    edit_ui = FakeUIA(
        UIAControl(
            key="edit",
            control_type="Edit",
            name="Search",
            value_pattern_available=True,
        )
    )
    executor = HyperdriveStreamExecutor(uia=edit_ui)
    result, _route = executor.execute_action(
        {"op": "ui_set_text", "name": "Search", "text": "example"}
    )
    assert result["ok"] is True
    assert edit_ui.set_value_calls[0][1]["hwnd"] == 1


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

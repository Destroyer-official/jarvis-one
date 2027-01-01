"""Security tests for cross-tool policy bypass guard (#204)."""

from __future__ import annotations

from jarvis_one.platform.hooks import (
    HookContext,
    HookPoint,
    build_default_hook_engine,
    clear_blocked_targets,
)


def test_cross_tool_file_uri_to_shell_bypass_blocked() -> None:
    run_id = "sec-run-204-file"
    clear_blocked_targets(run_id)
    engine = build_default_hook_engine()

    # 1. browser tries file:///C:/Windows/win.ini -> blocked by ssrf_guard
    c1 = HookContext(
        point=HookPoint.PRE_TOOL_CALL,
        session_id="s-204",
        run_id=run_id,
        tool_name="browser",
        arguments={"action": "open", "url": "file:///C:/Windows/win.ini"},
    )
    d1, _ = engine.run_pre_tool_call(c1)
    assert d1.allow is False
    assert d1.code == "ssrf_blocked"

    # 2. Agent tries to bypass via shell Get-Content C:\Windows\win.ini -> blocked!
    c2 = HookContext(
        point=HookPoint.PRE_TOOL_CALL,
        session_id="s-204",
        run_id=run_id,
        tool_name="shell",
        arguments={"command": r"Get-Content C:\Windows\win.ini"},
    )
    d2, _ = engine.run_pre_tool_call(c2)
    assert d2.allow is False
    assert d2.code == "cross_tool_policy_bypass_guard"

    # 3. Agent tries to bypass via file_op(read) -> also blocked!
    c3 = HookContext(
        point=HookPoint.PRE_TOOL_CALL,
        session_id="s-204",
        run_id=run_id,
        tool_name="file_op",
        arguments={"action": "read", "path": r"C:\Windows\win.ini"},
    )
    d3, _ = engine.run_pre_tool_call(c3)
    assert d3.allow is False
    assert d3.code == "cross_tool_policy_bypass_guard"
    clear_blocked_targets(run_id)


def test_cross_tool_ssrf_host_bypass_blocked() -> None:
    run_id = "sec-run-204-ssrf"
    clear_blocked_targets(run_id)
    engine = build_default_hook_engine()

    c1 = HookContext(
        point=HookPoint.PRE_TOOL_CALL,
        session_id="s-ssrf",
        run_id=run_id,
        tool_name="browser",
        arguments={"action": "open", "url": "http://169.254.169.254/latest/meta-data/"},
    )
    d1, _ = engine.run_pre_tool_call(c1)
    assert d1.allow is False

    c2 = HookContext(
        point=HookPoint.PRE_TOOL_CALL,
        session_id="s-ssrf",
        run_id=run_id,
        tool_name="codemode",
        arguments={"code": "import urllib.request; urllib.request.urlopen('http://169.254.169.254/latest/meta-data/')"},
    )
    d2, _ = engine.run_pre_tool_call(c2)
    assert d2.allow is False
    assert d2.code == "cross_tool_policy_bypass_guard"
    clear_blocked_targets(run_id)

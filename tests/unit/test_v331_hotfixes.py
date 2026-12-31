"""Unit tests for JARVIS v3.3.1 hotfixes."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from jarvis_one.platform.unified_agent import (
    UnifiedAgent,
    _looks_like_raw_tool_json,
    _new_run_context,
    _update_run_context,
    _verify_before_done,
)
from jarvis_one.platform.universal_tools import (
    UniversalToolSurface,
    _expand_windows_env_vars,
    _strip_ansi,
    validate_codemode_ast,
)


def test_ansi_strip_and_raw_json_detector() -> None:
    raw = "\x1b[32;1mName\x1b[0m\n----"
    assert _strip_ansi(raw) == "Name\n----"
    assert _looks_like_raw_tool_json('{"ok": true, "stdout": "", "returncode": 0}') is True
    assert _looks_like_raw_tool_json('{"ok": true, "snapshot": "<untrusted_reference_data>"}') is True
    assert _looks_like_raw_tool_json("Here is your disk space summary.") is False


def test_env_var_normalization_across_shell_file_op_and_codemode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEMP", str(tmp_path))
    expanded_cmd = _expand_windows_env_vars('New-Item -Path "%TEMP%\\jarvis_test" -Force')
    assert "%TEMP%" not in expanded_cmd
    assert str(tmp_path) in expanded_cmd

    surf = UniversalToolSurface()
    res = surf._exec_file_op(
        action="write",
        path="%TEMP%\\jarvis_test\\unit_ok.txt",
        content="HELLO_V331",
        old_str=None,
        new_str=None,
        run_id="test-run",
    )
    assert res["ok"] is True
    expected = tmp_path / "jarvis_test" / "unit_ok.txt"
    assert expected.is_file()
    assert expected.read_text(encoding="utf-8") == "HELLO_V331"

    ok1, repaired, err1 = validate_codemode_ast("import os\np = os.path.expanduser('%TEMP%\\foo')")
    assert ok1 is True, err1
    assert "os.path.expandvars" in repaired

    ok2, _, err2 = validate_codemode_ast("open(r'%TEMP%\\foo.txt', 'w')")
    assert ok2 is False
    assert "expandvars" in err2


@pytest.mark.asyncio
async def test_browser_rejects_placeholder_ref_eN() -> None:
    surf = UniversalToolSurface()
    res = await surf._exec_browser(action="click", ref="eN")
    assert res["ok"] is False
    assert "Invalid ref" in res["error"]


def test_subprocess_failed_blocks_false_positive_claim() -> None:
    ctx = _new_run_context()
    note = _update_run_context(
        ctx,
        "codemode",
        {"code": "subprocess.run(...)"},
        {"ok": True, "returncode": 1, "stderr": "No module named test_quotes_macro", "stdout": ""},
    )
    assert "[SUBPROCESS_FAILED" in note
    nudge = _verify_before_done(
        "The test_quotes_macro completed in 0.06 seconds and used 0 LLM calls.",
        ctx,
        [{"ok": True, "tool": "codemode"}],
    )
    assert nudge is not None
    assert "exited non-zero" in nudge


@pytest.mark.asyncio
async def test_fast_vs_deep_thinking_payload_and_no_raw_json_synthesis() -> None:
    captured_payloads: list[dict] = []

    class FakeResp:
        status_code = 200
        def raise_for_status(self) -> None:
            return None
        def json(self) -> dict:
            return {"choices": [{"message": {"role": "assistant", "content": "OK"}}], "timings": {"cache_n": 1500}}

    class FakeClient:
        is_closed = False
        async def post(self, url: str, json: dict) -> FakeResp:
            captured_payloads.append(json)
            return FakeResp()

    agent = UnifiedAgent()
    agent._http_client = FakeClient()  # type: ignore[assignment]
    await agent.run("hello", session_id="t-fast", effort="fast")
    await agent.run("hello", session_id="t-deep", effort="deep")
    assert captured_payloads[0]["model"] == "gguf-local"
    assert captured_payloads[0]["chat_template_kwargs"] == {"enable_thinking": False}
    assert captured_payloads[1]["model"] == "gguf-brain"
    assert captured_payloads[1]["chat_template_kwargs"] == {"enable_thinking": True}

    # Verify _synthesize_final_prose never returns raw tool JSON even if LLM echoes JSON
    agent2 = UnifiedAgent(
        llm_call=AsyncMock(return_value={"choices": [{"message": {"content": '{"ok": true, "stdout": ""}'}}]})
    )
    prose, _ = await agent2._synthesize_final_prose(
        [{"role": "user", "content": "check"}],
        [{"tool": "shell", "ok": True}],
        [],
        reason_hint="max steps reached",
    )
    assert not _looks_like_raw_tool_json(prose)
    assert "shell" in prose
    assert "Worked:" in prose

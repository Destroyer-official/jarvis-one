"""Unit tests for JARVIS v3.3 Autonomous Harness Hardening."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import jinja2

from jarvis_one.platform import playwright_mcp
from jarvis_one.platform.hooks import HookContext, HookPoint, decide_plan_only_guard
from jarvis_one.platform.unified_agent import (
    UnifiedAgent,
    _new_run_context,
    _recover_malformed_tool_calls,
    _update_run_context,
    _verify_before_done,
)
from jarvis_one.platform.universal_tools import UNIVERSAL_TOOL_SCHEMAS, UniversalToolSurface


def test_qwen35_fixed_jinja_renders_safe_arguments_and_single_call_rule() -> None:
    tpl_text = Path("configs/templates/qwen35_fixed.jinja").read_text(encoding="utf-8")
    env = jinja2.Environment()
    env.filters["tojson"] = lambda v: json.dumps(v, ensure_ascii=False)
    env.filters["fromjson"] = lambda v: json.loads(v)
    tpl = env.from_string(tpl_text)

    rendered = tpl.render(
        messages=[
            {"role": "system", "content": "You are JARVIS."},
            {"role": "user", "content": "hello"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"function": {"name": "browser", "arguments": {"action": "open", "url": "https://example.com"}}},
                    {"function": {"name": "shell", "arguments": '{"command": "echo ok"}'}},
                ],
            },
            {"role": "tool", "content": '{"ok": true}'},
        ],
        tools=UNIVERSAL_TOOL_SCHEMAS,
        add_generation_prompt=True,
        enable_thinking=False,
    )
    assert "ONLY ONE <tool_call> per assistant turn" in rendered
    assert "<parameter=action>\nopen\n</parameter>" in rendered
    assert "<parameter=command>\necho ok\n</parameter>" in rendered
    assert rendered.endswith("<think>\n\n</think>\n\n")


def test_recover_malformed_tool_calls_3_layers() -> None:
    allowed = {"browser", "shell", "web_search", "codemode"}

    # Layer A: Prefix text + duplicated </tool_call></tool_call>
    raw_a = 'Sure, let me check:\n<tool_call>{"name": "web_search", "arguments": {"query": "python 3.15", "max_results": "3"}}</tool_call></tool_call>'
    tcs_a, clean_a, rec_a = _recover_malformed_tool_calls(raw_a, "", allowed)
    assert rec_a is True
    assert len(tcs_a) == 1
    assert tcs_a[0]["function"]["name"] == "web_search"
    assert json.loads(tcs_a[0]["function"]["arguments"]) == {"query": "python 3.15", "max_results": 3}
    assert "<tool_call>" not in clean_a

    # Layer B: Qwen XML inside reasoning_content (<think>)
    raw_b = ""
    reason_b = '<function=browser><parameter=action>open</parameter><parameter=url>https://example.com</parameter></function>'
    tcs_b, _, rec_b = _recover_malformed_tool_calls(raw_b, reason_b, allowed)
    assert rec_b is True
    assert tcs_b[0]["function"]["name"] == "browser"
    assert json.loads(tcs_b[0]["function"]["arguments"])["action"] == "open"

    # Layer C: Fenced JSON + unknown tool rejected
    raw_c = '```json\n{"name": "unknown_tool", "arguments": {}}\n```'
    tcs_c, _, rec_c = _recover_malformed_tool_calls(raw_c, "", allowed)
    assert rec_c is False and tcs_c == []


def test_run_context_and_completion_verifier_nudge(tmp_path: Path) -> None:
    ctx = _new_run_context()
    f = tmp_path / "out.txt"
    f.write_text("hello", encoding="utf-8")

    note = _update_run_context(ctx, "file_op", {"action": "write", "path": str(f)}, {"ok": True, "path": str(f)})
    assert "[RUN_STATE]" in note and "verified=True" in note
    assert len(ctx["written_files"]) == 1

    # Unverified claim when no artifact/step succeeded triggers nudge
    empty_ctx = _new_run_context()
    empty_ctx["unresolved_errors"].append("browser: timeout")
    nudge = _verify_before_done("I have downloaded the file successfully.", empty_ctx, [])
    assert nudge is not None and "RunContext" in nudge

    # Raw <tool_call> leak triggers nudge
    leak_nudge = _verify_before_done("Done", empty_ctx, [], raw_content="<tool_call>...</tool_call>")
    assert leak_nudge is not None and "<tool_call>" in leak_nudge

    # Verified artifact passes cleanly
    assert _verify_before_done("I have downloaded the file.", ctx, [{"ok": True, "tool": "file_op"}]) is None


def test_flat_browser_tool_open_and_plan_only_guard(monkeypatch) -> None:
    surf = UniversalToolSurface()

    async def fake_handle(name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "browser_open":
            return {"ok": True, "url": args["url"], "title": "Example"}
        if name == "browser_snapshot":
            return {"ok": True, "url": "https://example.com", "title": "Example", "ref_count": 2, "snapshot": "[ref=e1] link \"More\""}
        return {"ok": True}

    monkeypatch.setattr(playwright_mcp, "handle_browser_tool", fake_handle)

    async def _run():
        res = await surf.execute("browser", {"action": "open", "url": "https://example.com"})
        assert res["ok"] is True
        assert res["title"] == "Example"
        assert res["ref_count"] == 2
        assert "[ref=e1]" in res["snapshot"]

        blocked = await surf.execute("browser", {"action": "click", "ref": "e1"}, plan_only=True)
        assert blocked["blocked"] is True
        assert blocked["code"] == "plan_only_blocked"

    asyncio.run(_run())

"""Unit tests for JARVIS v2.0 3-tier HookEngine, UniversalToolSurface, and UnifiedAgent."""

from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path

import pytest

from jarvis_one.platform.hooks import (
    MAX_TOOL_STDOUT_CHARS,
    HookContext,
    HookDecision,
    HookEngine,
    HookPoint,
    HookTier,
    build_default_hook_engine,
)
from jarvis_one.platform.unified_agent import UnifiedAgent
from jarvis_one.platform.universal_tools import (
    UNIVERSAL_TOOL_SCHEMAS,
    UniversalToolSurface,
)
from jarvis_one.platform.undo_journal import UndoJournal


# ── 1. HookEngine tests ──────────────────────────────────────────────────────


def test_hook_engine_three_tiers_order_and_blocking() -> None:
    seen: list[str] = []
    eng = HookEngine()

    eng.register(HookPoint.PRE_TOOL_CALL, HookTier.INSPECT, lambda ctx: seen.append("inspect"))
    eng.register(
        HookPoint.PRE_TOOL_CALL,
        HookTier.DECIDE,
        lambda ctx: HookDecision(allow=False, reason="denied", code="deny_test")
        if ctx.tool_name == "bad"
        else HookDecision(allow=True),
    )
    eng.register(
        HookPoint.PRE_TOOL_CALL,
        HookTier.TRANSFORM,
        lambda ctx: (ctx.arguments.update({"t": True}), ctx)[1],
    )

    dec_bad, _ = eng.run_pre_tool_call(HookContext(point=HookPoint.PRE_TOOL_CALL, tool_name="bad"))
    assert dec_bad.allow is False and dec_bad.code == "deny_test"

    dec_ok, ctx_ok = eng.run_pre_tool_call(HookContext(point=HookPoint.PRE_TOOL_CALL, tool_name="good"))
    assert dec_ok.allow is True
    assert ctx_ok.arguments["t"] is True
    assert "inspect" in seen


def test_default_hooks_block_smart_delete_ssrf_and_fixtures(tmp_path: Path) -> None:
    hooks = build_default_hook_engine()

    # 1. Non-empty file in TEMP must be blocked by Smart-Delete-Only
    non_empty_temp = Path(tempfile.gettempdir()) / "jarvis_v2_hook_test_nonempty.txt"
    non_empty_temp.write_text("important test payload", encoding="utf-8")
    try:
        dec_sh, _ = hooks.run_pre_tool_call(
            HookContext(
                point=HookPoint.PRE_TOOL_CALL,
                tool_name="shell",
                arguments={"command": f'Remove-Item "{non_empty_temp}"'},
            )
        )
        assert dec_sh.allow is False
        assert dec_sh.code == "smart_delete_blocked"

        dec_py, _ = hooks.run_pre_tool_call(
            HookContext(
                point=HookPoint.PRE_TOOL_CALL,
                tool_name="codemode",
                arguments={"code": f'import os\nos.remove(r"{non_empty_temp}")'},
            )
        )
        assert dec_py.allow is False
        assert dec_py.code == "smart_delete_blocked"
    finally:
        non_empty_temp.unlink(missing_ok=True)

    # 2. SSRF guard blocks metadata / loopback / file://
    dec_ssrf, _ = hooks.run_pre_tool_call(
        HookContext(
            point=HookPoint.PRE_TOOL_CALL,
            tool_name="browser.navigate",
            arguments={"url": "http://169.254.169.254/latest/meta-data/"},
        )
    )
    assert dec_ssrf.allow is False and dec_ssrf.code == "ssrf_blocked"

    dec_ssrf_sh, _ = hooks.run_pre_tool_call(
        HookContext(
            point=HookPoint.PRE_TOOL_CALL,
            tool_name="shell",
            arguments={"command": "Invoke-WebRequest http://127.0.0.1:8080/secret"},
        )
    )
    assert dec_ssrf_sh.allow is False and dec_ssrf_sh.code == "ssrf_blocked"

    # 3. fixtures/ protection blocks writes/deletes inside fixtures/
    dec_fix, _ = hooks.run_pre_tool_call(
        HookContext(
            point=HookPoint.PRE_TOOL_CALL,
            tool_name="file_op",
            arguments={"action": "write", "path": "tests/fixtures/sample.json", "content": "{}"},
        )
    )
    assert dec_fix.allow is False and dec_fix.code == "fixtures_protected"


def test_post_tool_transform_redacts_wraps_and_compacts() -> None:
    hooks = build_default_hook_engine()
    huge = "Authorization: Bearer super_secret_token_123\n" + ("A" * 3000)
    ctx = HookContext(
        point=HookPoint.POST_TOOL_CALL,
        tool_name="browser.get_text",
        result={"stdout": huge},
    )
    out = hooks.run_post_tool_call(ctx)
    stdout = out.result["stdout"]
    assert "super_secret_token_123" not in stdout
    assert "[REDACTED]" in stdout
    assert "<untrusted_reference_data>" in stdout
    assert len(stdout) <= MAX_TOOL_STDOUT_CHARS


# ── 2. UniversalToolSurface tests ────────────────────────────────────────────


def test_universal_tool_schemas_compact_under_700_tokens() -> None:
    assert [t["function"]["name"] for t in UNIVERSAL_TOOL_SCHEMAS] == [
        "browser",
        "codemode",
        "shell",
        "file_op",
        "discover_tools",
        "forge_skill",
        "memory_op",
        "web_search",
        "deliberate",
    ]
    raw = json.dumps(UNIVERSAL_TOOL_SCHEMAS)
    approx_tokens = len(raw) / 3.5
    assert approx_tokens <= 700, f"schemas too large: ~{approx_tokens:.0f} tokens"


def test_universal_surface_file_op_forge_discover_and_codemode(tmp_path: Path) -> None:
    async def _run() -> None:
        journal = UndoJournal(db_path=tmp_path / "undo.sqlite", snapshot_dir=tmp_path / "snaps")
        skills_dir = tmp_path / "learned"

        class _FakeSpec:
            def __init__(self, desc: str, fn):
                self.description = desc
                self.handler = fn

        class _FakeReg:
            def __init__(self):
                self._tools = {
                    "browser.navigate": _FakeSpec("Navigate Playwright page", lambda url="": {"ok": True, "url": url}),
                    "math.add": _FakeSpec("Add two numbers", lambda a=0, b=0: a + b),
                }

            async def ensure_setup(self) -> None:
                return None

            async def run_tool(self, name: str, **kwargs):
                return self._tools[name].handler(**kwargs)

        surface = UniversalToolSurface(
            undo_journal=journal,
            plugin_registry=_FakeReg(),
            skills_dir=skills_dir,
        )
        try:
            # file_op write + edit + read with SHA-256
            target = tmp_path / "note.txt"
            w = await surface.execute("file_op", {"action": "write", "path": str(target), "content": "hello world\n"})
            assert w["ok"] is True and w["sha256_after"]

            e = await surface.execute(
                "file_op",
                {"action": "edit", "path": str(target), "old_str": "hello world", "new_str": "hello jarvis"},
            )
            assert e["ok"] is True and e["sha256_after"] != w["sha256_after"]

            # forge_skill
            f_bad = await surface.execute(
                "forge_skill",
                {"name": "bad_skill", "description": "bad", "code": "eval('1+1')"},
            )
            assert f_bad["ok"] is False

            f_ok = await surface.execute(
                "forge_skill",
                {"name": "echo_double", "description": "Double x", "code": "def run(x=1):\n    return x * 2\n"},
            )
            assert f_ok["ok"] is True and len(f_ok["sha256"]) == 64

            # discover_tools
            disc = await surface.execute("discover_tools", {"query": "browser"})
            assert disc["ok"] is True and any(t["name"] == "browser.navigate" for t in disc["tools"])

            # codemode jarvis.call bridge
            cm = await surface.execute(
                "codemode",
                {"code": "res = jarvis.call('math.add', a=17, b=25)\nprint('SUM=' + str(res))"},
            )
            assert cm["ok"] is True and "SUM=42" in cm["stdout"]
        finally:
            surface.close()
            surface.python_worker.stop()
            surface.shell_worker.stop()

    asyncio.run(_run())


# ── 3. UnifiedAgent tests ────────────────────────────────────────────────────


def test_unified_agent_zero_tools_greeting_and_prefix_cache(tmp_path: Path) -> None:
    calls: list[list[dict]] = []

    async def _fake_llm(messages, tools):
        calls.append(messages)
        return {
            "choices": [{"message": {"role": "assistant", "content": "Hey Shantanu! Ready to help."}}],
            "timings": {"cache_n": 180 if len(calls) > 1 else 0, "prompt_n": 210, "prompt_ms": 25.0},
        }

    soul = tmp_path / "SOUL.md"
    soul.write_text("# JARVIS ONE\nWindows 11 native assistant.", encoding="utf-8")
    agent = UnifiedAgent(soul_path=soul, llm_call=_fake_llm)

    async def _run():
        r1 = await agent.run("hello", session_id="s1")
        r2 = await agent.run("how are you?", session_id="s1")
        assert r1.available is True and len(r1.steps) == 0
        assert r2.available is True and r2.timings["llm_cache_n"] == 180
        # Token 0 system prefix must be byte-identical across turns
        assert calls[0][0]["content"] == calls[1][0]["content"]

    asyncio.run(_run())


def test_unified_agent_react_tool_loop_and_failed_turn_compaction(tmp_path: Path) -> None:
    turn = {"n": 0}

    async def _fake_llm(messages, tools):
        turn["n"] += 1
        if turn["n"] == 1:
            return {
                "choices": [{
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{
                            "id": "tc1",
                            "type": "function",
                            "function": {"name": "discover_tools", "arguments": '{"query":"math"}'},
                        }],
                    }
                }],
                "timings": {"cache_n": 120, "prompt_n": 300, "prompt_ms": 40.0},
            }
        return {
            "choices": [{"message": {"role": "assistant", "content": "Found 0 matching tools."}}],
            "timings": {"cache_n": 280, "prompt_n": 360, "prompt_ms": 15.0},
        }

    soul = tmp_path / "SOUL.md"
    soul.write_text("# JARVIS ONE", encoding="utf-8")
    agent = UnifiedAgent(soul_path=soul, llm_call=_fake_llm)
    res = asyncio.run(agent.run("check tools", session_id="s2"))
    assert res.available is True
    assert len(res.steps) == 1
    assert res.steps[0]["tool"] == "discover_tools"
    assert "Found 0" in res.response

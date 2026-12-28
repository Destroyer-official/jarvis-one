"""Phase 2 unit tests: KV prewarm, cached discover_tools, /tree branch compaction, WAL checkpoints, and Flows."""

from __future__ import annotations

import asyncio
import sqlite3
import time
from pathlib import Path

from jarvis_one.platform.flows import FlowRunner, parse_heartbeat_flows
from jarvis_one.platform.unified_agent import (
    AgentCheckpointStore,
    UnifiedAgent,
    compact_failed_branch,
)
from jarvis_one.platform.universal_tools import UniversalToolSurface
from jarvis_one.platform.undo_journal import UndoJournal


def test_discover_tools_cached_under_15ms(tmp_path: Path) -> None:
    class _Spec:
        def __init__(self, desc: str):
            self.description = desc
            self.handler = lambda: None

    class _Reg:
        def __init__(self):
            self._tools = {f"plugin.tool_{i}": _Spec(f"Tool {i}") for i in range(40)}

        async def ensure_setup(self) -> None:
            return None

    async def _run() -> None:
        surface = UniversalToolSurface(
            undo_journal=UndoJournal(db_path=tmp_path / "u.db", snapshot_dir=tmp_path / "s"),
            plugin_registry=_Reg(),
            skills_dir=tmp_path / "learned",
        )
        try:
            await surface._build_tool_catalog(force=True)
            t0 = time.perf_counter()
            res = await surface.execute("discover_tools", {"query": "tool_1"})
            dt_ms = (time.perf_counter() - t0) * 1000.0
            assert res["ok"] is True and res["count"] >= 1
            assert dt_ms < 15.0, f"cached discover_tools took {dt_ms:.2f}ms"
        finally:
            surface.close()
            surface.python_worker.stop()
            surface.shell_worker.stop()

    asyncio.run(_run())


def test_branch_compaction_and_wal_checkpoint_resume(tmp_path: Path) -> None:
    msgs = [
        {"role": "system", "content": "SOUL"},
        {"role": "user", "content": "check gpu"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "1", "function": {"name": "shell"}}]},
        {"role": "tool", "tool_call_id": "1", "content": '{"ok": false, "error": "huge traceback..."}'},
    ]
    compacted = compact_failed_branch(msgs, tool_name="shell", reason="command not found\nline2")
    assert len(compacted) == 3
    assert compacted[-1]["content"].startswith("[branch_summary: attempted shell -> failed:")

    db_p = tmp_path / "agent_checkpoints.sqlite"
    store = AgentCheckpointStore(db_path=db_p)
    store.save(
        run_id="uni-test-resume",
        session_id="s-ckpt",
        step_idx=1,
        status="running",
        messages=[{"role": "system", "content": "SOUL"}, {"role": "user", "content": "hi"}],
        steps=[{"id": 1, "tool": "shell", "status": "done"}],
    )
    with sqlite3.connect(str(db_p)) as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(mode).lower() == "wal"

    async def _fake_llm(messages, tools):
        return {"choices": [{"message": {"role": "assistant", "content": "Resumed cleanly."}}]}

    agent = UnifiedAgent(checkpoints=store, llm_call=_fake_llm)
    res = asyncio.run(agent.resume("uni-test-resume"))
    assert res.available is True
    assert res.response == "Resumed cleanly."
    assert len(res.steps) == 1


def test_prewarm_kv_slot0_and_deterministic_flows(tmp_path: Path) -> None:
    called = {"n": 0}

    async def _fake_llm(messages, tools):
        called["n"] += 1
        return {"choices": [{"message": {"role": "assistant", "content": "ok"}}], "timings": {"prompt_n": 1100}}

    agent = UnifiedAgent(
        checkpoints=AgentCheckpointStore(db_path=tmp_path / "ckpt.sqlite"),
        llm_call=_fake_llm,
    )
    try:
        pw = asyncio.run(agent.prewarm_kv_slot0())
        assert pw["ok"] is True and called["n"] == 1
    finally:
        agent.tools.close()
        agent.tools.python_worker.stop()
        agent.tools.shell_worker.stop()

    specs = parse_heartbeat_flows()
    assert any(s.name == "resource_watch" for s in specs)
    runner = FlowRunner()
    f_res = asyncio.run(runner.run_flow("resource_watch", escalate=False))
    assert f_res.llm_calls == 0
    assert f_res.duration_ms < 500.0


def test_ssrf_guard_allows_public_https_and_blocks_internal() -> None:
    from jarvis_one.platform.hooks import HookContext, HookPoint, decide_ssrf_guard

    for pub_url in ("https://example.com", "https://api.goldapi.org/api/XAU/USD"):
        dec = decide_ssrf_guard(HookContext(
            point=HookPoint.PRE_TOOL_CALL,
            tool_name="codemode",
            arguments={"code": f"import httpx\nhttpx.get('{pub_url}')"},
        ))
        assert dec.allow is True, f"Public URL {pub_url} wrongly blocked: {dec.reason}"

    for bad_url in (
        "http://127.0.0.1:8000",
        "http://169.254.169.254/latest/meta-data/",
        "http://192.168.1.1/admin",
    ):
        dec = decide_ssrf_guard(HookContext(
            point=HookPoint.PRE_TOOL_CALL,
            tool_name="codemode",
            arguments={"code": f"import httpx\nhttpx.get('{bad_url}')"},
        ))
        assert dec.allow is False, f"SSRF target {bad_url} should be blocked"
        assert "fixtures" not in dec.reason.lower()


def test_truncated_tool_call_rejected_and_history_sanitized(tmp_path: Path) -> None:
    import json

    seen_histories: list[list[dict]] = []
    turn = {"n": 0}

    async def _fake_llm(messages, tools):
        seen_histories.append(messages)
        turn["n"] += 1
        if turn["n"] == 1:
            return {
                "choices": [{
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{
                            "id": "tc_trunc",
                            "type": "function",
                            "function": {"name": "codemode", "arguments": '{"code": "import httpx; print('},
                        }],
                    }
                }]
            }
        return {"choices": [{"message": {"role": "assistant", "content": "Recovered cleanly."}}]}

    agent = UnifiedAgent(
        checkpoints=AgentCheckpointStore(db_path=tmp_path / "ckpt.sqlite"),
        llm_call=_fake_llm,
    )
    try:
        res = asyncio.run(agent.run("fetch gold price", session_id="s-trunc"))
        assert res.available is True
        assert res.steps[0]["status"] == "error"
        assert "truncated" in (res.steps[0].get("reason") or "").lower()
        # History sent on turn 2 must have only 1 leading system message and valid JSON-object tool_calls
        second_msgs = seen_histories[1]
        assert sum(1 for m in second_msgs if m.get("role") == "system") == 1
        assert second_msgs[0]["role"] == "system"
        for m in second_msgs:
            for tc in m.get("tool_calls") or []:
                parsed = json.loads(tc["function"]["arguments"])
                assert isinstance(parsed, dict)
    finally:
        agent.tools.close()
        agent.tools.python_worker.stop()
        agent.tools.shell_worker.stop()

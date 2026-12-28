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

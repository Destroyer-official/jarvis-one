"""Unit tests for JARVIS v3.4.2 fixes."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

from jarvis_one.platform.unified_agent import UnifiedAgent
from jarvis_one.platform.universal_tools import UniversalToolSurface, validate_codemode_ast


def test_file_op_rejects_binary_sqlite_and_bad_drive(tmp_path: Path) -> None:
    surf = UniversalToolSurface()
    db_path = tmp_path / "test.sqlite"
    db_path.write_bytes(b"SQLite format 3\x00" + b"\x00" * 32)
    res_db = surf._exec_file_op(
        action="read",
        path=str(db_path),
        content=None,
        old_str=None,
        new_str=None,
        run_id="t-db",
    )
    assert res_db["ok"] is False
    assert "sqlite3" in res_db["error"].lower()

    # Non-existent D:\Users\... when C:\Users exists
    if Path("C:\\Users").is_dir() and not Path("D:\\Users").exists():
        res_drv = surf._exec_file_op(
            action="write",
            path=r"D:\Users\nonexistent_v342\test.txt",
            content="hi",
            old_str=None,
            new_str=None,
            run_id="t-drv",
        )
        assert res_drv["ok"] is False
        assert "%TEMP%" in res_drv["error"]


def test_memory_op_delete_cleans_matching_items() -> None:
    @dataclass
    class FakeItem:
        id: str
        summary: str
        metadata: dict

    class FakeMemory:
        def __init__(self) -> None:
            self.items = [
                FakeItem("m1", "test bench codename: ALPHA_100", {"session_id": "s1"}),
                FakeItem("m2", "user likes dark mode", {"session_id": "s1"}),
            ]
        def recall(self, session_id: str, query: str, **kwargs) -> list[FakeItem]:
            return [i for i in self.items if query.lower() in i.summary.lower()]
        def forget(self, session_id: str, mem_id: str) -> bool:
            before = len(self.items)
            self.items = [i for i in self.items if i.id != mem_id]
            return len(self.items) < before

    mem = FakeMemory()
    surf = UniversalToolSurface(memory=mem)
    res = surf._exec_memory_op(action="delete", query_or_fact="ALPHA_100", session_id="s1")
    assert res["ok"] is True
    assert res["deleted_count"] == 1
    assert res["deleted_ids"] == ["m1"]
    assert len(mem.items) == 1


@pytest.mark.asyncio
async def test_internal_jarvis_tools_discoverable_and_ast_valid() -> None:
    surf = UniversalToolSurface()
    disc = await surf._exec_discover_tools(query="jarvis")
    names = {t["name"] for t in disc["tools"]}
    assert "jarvis.evolution_scorecard" in names
    assert "jarvis.observer_status" in names
    assert "jarvis.models_sleep" in names
    assert "jarvis.models_wake" in names

    ok, _, err = validate_codemode_ast("res = jarvis.call('jarvis.evolution_scorecard')", known_tools=names)
    assert ok is True, err


def test_unified_agent_read_timeout_300s() -> None:
    agent = UnifiedAgent()
    client = agent._get_http_client()
    assert client.timeout.read == 300.0


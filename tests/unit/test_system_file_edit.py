"""Unit tests for targeted `system.file_edit` tool and `edit_text_file`."""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

import pytest

from jarvis_one.platform import orchestrator, system_ops, undo_journal as undo_journal_mod
from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.undo_journal import UndoJournal
from jarvis_one.plugins.system_os.plugin import SystemOSPlugin


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_file_edit_unique_and_undo_journal_restore(tmp_path: Path) -> None:
    target = tmp_path / "sample.py"
    original = "def greet():\n    return 'hello'\n"
    target.write_text(original, encoding="utf-8")
    original_sha = _sha256(target)

    journal = UndoJournal(db_path=tmp_path / "undo.sqlite", snapshot_dir=tmp_path / "snaps")
    res = system_ops.edit_text_file(
        str(target),
        "return 'hello'",
        "return 'world'",
        run_id="run-edit-1",
        undo_journal=journal,
        undo_dir=tmp_path / "undo_jsonl",
        home=tmp_path,
    )
    assert res["ok"] is True
    assert res["replacements"] == 1
    assert res["pre_sha256"] == original_sha
    assert res["post_sha256"] == _sha256(target)
    assert "return 'world'" in target.read_text(encoding="utf-8")

    undone = journal.undo_run("run-edit-1")
    assert undone["ok"] is True
    assert undone["restored_files"] == [str(target.resolve())]
    assert _sha256(target) == original_sha


def test_file_edit_zero_match_error(tmp_path: Path) -> None:
    target = tmp_path / "notes.txt"
    target.write_text("alpha\nbeta\n", encoding="utf-8")
    before_sha = _sha256(target)

    journal = UndoJournal(db_path=tmp_path / "undo.sqlite", snapshot_dir=tmp_path / "snaps")
    res = system_ops.edit_text_file(
        str(target),
        "gamma",
        "delta",
        run_id="run-zero",
        undo_journal=journal,
        undo_dir=tmp_path / "undo_jsonl",
        home=tmp_path,
    )
    assert res["ok"] is False
    assert "not found" in res["reason"].lower()
    assert _sha256(target) == before_sha


def test_file_edit_multiple_match_error(tmp_path: Path) -> None:
    target = tmp_path / "dup.py"
    target.write_text("x = 1\ny = 2\nx = 1\n", encoding="utf-8")
    before_sha = _sha256(target)

    journal = UndoJournal(db_path=tmp_path / "undo.sqlite", snapshot_dir=tmp_path / "snaps")
    res = system_ops.edit_text_file(
        str(target),
        "x = 1",
        "x = 99",
        run_id="run-multi",
        undo_journal=journal,
        undo_dir=tmp_path / "undo_jsonl",
        home=tmp_path,
    )
    assert res["ok"] is False
    assert "2 locations" in res["reason"]
    assert "context" in res["reason"].lower()
    assert _sha256(target) == before_sha


@pytest.mark.parametrize(
    ("filename", "initial", "old_str", "bad_new_str"),
    [
        ("broken.py", "def f():\n    return 1\n", "return 1", "return ("),
        ("broken.json", '{"a": 1, "b": 2}\n', '"b": 2', '"b": '),
        ("broken.yaml", "a: 1\nb: 2\n", "b: 2", "b: [1, 2"),
    ],
)
def test_file_edit_syntax_error_auto_rollback(
    tmp_path: Path,
    filename: str,
    initial: str,
    old_str: str,
    bad_new_str: str,
) -> None:
    target = tmp_path / filename
    target.write_text(initial, encoding="utf-8")
    original_sha = _sha256(target)

    journal = UndoJournal(db_path=tmp_path / "undo.sqlite", snapshot_dir=tmp_path / "snaps")
    res = system_ops.edit_text_file(
        str(target),
        old_str,
        bad_new_str,
        run_id="run-syntax",
        undo_journal=journal,
        undo_dir=tmp_path / "undo_jsonl",
        home=tmp_path,
    )
    assert res["ok"] is False
    assert res["rolled_back"] is True
    assert "rolled back" in res["reason"].lower()
    assert _sha256(target) == original_sha
    assert target.read_text(encoding="utf-8") == initial


def test_plugin_exposes_compact_system_file_edit_and_not_pinned(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert "system.file_edit" not in orchestrator._PINNED_UNIVERSAL_TOOLS
    monkeypatch.setattr(undo_journal_mod, "DATA_DIR", tmp_path)
    monkeypatch.setattr(system_ops, "DATA_DIR", tmp_path)

    async def _run() -> None:
        plugin = SystemOSPlugin()
        await plugin.setup(
            PluginContext(
                settings={
                    "system_os": {
                        "enabled": True,
                        "require_approval": True,
                        "full_pc_access": True,
                        "audit_log": str(tmp_path / "audit.jsonl"),
                    }
                },
                events=EventBus(),
            )
        )
        tools = {spec.name: spec for spec in plugin.tools()}
        assert "system.file_edit" in tools
        spec = tools["system.file_edit"]
        assert spec.safety == "caution"
        assert set(spec.parameters["properties"].keys()) == {"path", "old_str", "new_str"}
        assert spec.parameters["required"] == ["path", "old_str", "new_str"]

        target = tmp_path / "cfg.json"
        target.write_text('{"mode": "dev"}\n', encoding="utf-8")

        blocked = await spec.handler(path=str(target), old_str='"dev"', new_str='"prod"', approved=False)
        assert blocked["allowed"] is False
        assert blocked["decision"] == "approval_required"

        allowed = await spec.handler(path=str(target), old_str='"dev"', new_str='"prod"', approved=True)
        assert allowed["allowed"] is True
        assert allowed["ok"] is True
        assert '"prod"' in target.read_text(encoding="utf-8")

    asyncio.run(_run())

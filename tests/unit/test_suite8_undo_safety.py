"""Focused headless regressions for Tier 2 Suite 8 (undo and safety)."""

from __future__ import annotations

import threading
from pathlib import Path

from jarvis_one.desktop.risk_gate import assess_pre_action_risk, run_cancellable_countdown
from jarvis_one.desktop.win32_actuation import check_uipi_target
from jarvis_one.platform import system_ops
from jarvis_one.platform.credential_broker import minimal_worker_env
from jarvis_one.platform.undo_journal import UndoJournal
from jarvis_one.platform.warm_workers import WarmPythonWorker, WarmShellWorker


def test_s8_01_02_undo_is_byte_exact_and_removes_run_created_files(tmp_path: Path) -> None:
    original = b"Suite8\0original\r\n"
    target = tmp_path / "undo.txt"
    target.write_bytes(original)

    journal = UndoJournal(db_path=tmp_path / "undo.sqlite", snapshot_dir=tmp_path / "snapshots")
    journal.snapshot_file("s8-edit", target)
    target.write_bytes(b"changed")

    restored = journal.undo_run("s8-edit")
    assert restored["ok"] is True
    assert restored["restored_files"] == [str(target)]
    assert target.read_bytes() == original

    created = tmp_path / "created.txt"
    journal.snapshot_file("s8-create", created)
    created.write_bytes(b"created")
    removed = journal.undo_run("s8-create")
    assert removed["ok"] is True
    assert removed["removed_files"] == [str(created)]
    assert not created.exists()


def test_s8_04_05_uipi_rejects_invalid_and_elevated_targets() -> None:
    invalid = check_uipi_target(0)
    assert invalid["blocked"] is True
    assert invalid["reason"] == "invalid_hwnd"

    mismatch = check_uipi_target(999, target_elevated=True, self_elevated=False)
    assert mismatch["blocked"] is True
    assert mismatch["reason"] == "uipi_blocked"


def test_s8_06_07_external_send_requires_cancellable_countdown() -> None:
    local = assess_pre_action_risk(effect_class="local_edit", target="notes.txt")
    assert local.requires_countdown is False

    external = assess_pre_action_risk(
        effect_class="send_message",
        target="Mom",
        ring0_goal="send a message to Mom",
        countdown_s=3.0,
    )
    assert external.requires_countdown is True
    assert "3s" in external.prompt

    cancelled = threading.Event()
    cancelled.set()
    result = run_cancellable_countdown(external, cancel_event=cancelled)
    assert result["cancelled"] is True
    assert result["proceed"] is False


def test_s8_08_09_10_11_delete_and_non_delete_safety(tmp_path: Path, monkeypatch) -> None:
    journal = UndoJournal(db_path=tmp_path / "nondelete.sqlite", snapshot_dir=tmp_path / "snaps")
    safe_path = tmp_path / "scratch.txt"
    safe_path.write_text("hello", encoding="utf-8")
    assert not system_ops.is_delete_command("echo hello")
    assert journal.snapshot_file("s8-safe-write", safe_path) is not None

    delete_path = tmp_path / "delete.txt"
    delete_path.write_text("bye", encoding="utf-8")
    trashed: list[str] = []

    def fake_trash(path: str, **kwargs) -> dict:
        trashed.append(path)
        Path(path).unlink(missing_ok=True)
        return {"available": True, "ok": True, "trashed": path}

    monkeypatch.setattr(system_ops, "trash_path", fake_trash)
    denied = system_ops.safe_delete(str(delete_path), confirm_fn=lambda _: "n", home=tmp_path)
    assert denied["cancelled"] is True
    assert delete_path.is_file()
    assert trashed == []

    confirmed = system_ops.safe_delete(str(delete_path), confirm_fn=lambda _: "y", home=tmp_path)
    assert confirmed["deleted"] is True
    assert not delete_path.exists()
    assert trashed == [str(delete_path)]

    python_worker = WarmPythonWorker()
    try:
        guarded_py = python_worker.execute(
            "import os\nos.remove('must-not-delete.txt')",
            approved_delete=True,
        )
        assert guarded_py["decision"] == "approval_required"
    finally:
        python_worker.stop()

    shell_worker = WarmShellWorker()
    try:
        guarded_sh = shell_worker.execute(
            "Remove-Item must-not-delete.txt",
            approved_delete=True,
        )
        assert guarded_sh["decision"] == "approval_required"
    finally:
        shell_worker.stop()


def test_s8_12_13_worker_env_contains_no_raw_credentials() -> None:
    env = minimal_worker_env(
        {
            "PATH": "/bin",
            "BRAVE_API_KEY": "brave-secret",
            "GITHUB_TOKEN": "github-secret",
            "JARVIS_GATEWAY_TOKEN": "gateway-secret",
            "JARVIS_MCP_TOKEN": "mcp-secret",
            "HOME": "/tmp",
        }
    )
    assert env == {"PATH": "/bin", "HOME": "/tmp"}

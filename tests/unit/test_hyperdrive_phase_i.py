"""Phase I unit tests: UndoJournal, negative multi-monitor coords, UIPI & 3s risk gate."""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

from jarvis_one.desktop.risk_gate import assess_pre_action_risk, run_cancellable_countdown
from jarvis_one.desktop import win32_actuation
from jarvis_one.desktop.win32_actuation import check_uipi_target, norm_to_px, px_to_norm
from jarvis_one.platform.undo_journal import UndoJournal


def test_undo_journal_files_clipboard_git_and_gui_hints(tmp_path: Path) -> None:
    f = tmp_path / "doc.txt"
    f.write_text("v1 original", encoding="utf-8")
    clip = {"text": "old clip"}

    j = UndoJournal(db_path=tmp_path / "u.sqlite", snapshot_dir=tmp_path / "s")
    j.snapshot_file("r1", f)
    j.record_clipboard("r1", clip["text"])
    j.record_git_state("r1", tmp_path, "abc1234", "diff --git ...")
    j.record_gui_edit("r1", "notepad.exe", edit_count=3)

    f.write_text("v2 overwritten", encoding="utf-8")
    clip["text"] = "new clip"

    res = j.undo_run("r1", set_clipboard_fn=lambda t: clip.__setitem__("text", t))
    assert res["ok"] is True
    assert f.read_text(encoding="utf-8") == "v1 original"
    assert clip["text"] == "old clip"
    assert res["gui_undo_hints"] == [{"app": "notepad.exe", "ctrl_z_count": 3}]
    assert res["git_hints"][0]["commit_sha"] == "abc1234"
    missing = j.undo_run("nonexistent_run_999")
    assert missing["ok"] is False
    assert missing["errors"] == ["unknown_run_id:nonexistent_run_999"]


def test_undo_journal_removes_files_created_by_run(tmp_path: Path) -> None:
    target = tmp_path / "created.txt"
    journal = UndoJournal(db_path=tmp_path / "undo.sqlite", snapshot_dir=tmp_path / "snapshots")

    snapshot = journal.snapshot_file("create-run", target)
    assert snapshot is not None and snapshot["existed"] is False
    target.write_bytes(b"created during run")

    result = journal.undo_run("create-run")

    assert result["ok"] is True
    assert result["removed_files"] == [str(target)]
    assert not target.exists()


def test_multi_monitor_negative_virtual_screen_coords() -> None:
    # Secondary monitor placed LEFT and ABOVE primary: (-1920, -1080) to (1920, 1080)
    bounds = (-1920, -1080, 3840, 2160)
    px, py = norm_to_px(0.0, 0.0, bounds)
    assert (px, py) == (-1920, -1080)
    nx, ny = px_to_norm(-960, -540, bounds)
    assert 0.24 <= nx <= 0.26 and 0.24 <= ny <= 0.26


def test_dpi_awareness_retry_and_existing_context(monkeypatch) -> None:
    monkeypatch.setattr(win32_actuation, "IS_WINDOWS", True)
    monkeypatch.setattr(win32_actuation, "_dpi_applied", False)

    calls = {"set": 0}

    def set_context(_context):
        calls["set"] += 1
        return False

    def get_context():
        return SimpleNamespace(
            value=18446744073709551612,
            restype=None,
        )

    set_context.argtypes = None
    set_context.restype = None
    get_context.restype = None
    fake_user32 = SimpleNamespace(
        SetProcessDpiAwarenessContext=set_context,
        GetThreadDpiAwarenessContext=get_context,
    )
    monkeypatch.setattr(
        win32_actuation.ctypes,
        "windll",
        SimpleNamespace(user32=fake_user32),
        raising=False,
    )

    assert win32_actuation.ensure_dpi_awareness() is True
    assert calls["set"] == 1
    assert win32_actuation._dpi_applied is True


def test_uipi_mismatch_and_pre_action_3s_cancellable_countdown() -> None:
    invalid_target = check_uipi_target(0)
    assert invalid_target["blocked"] is True
    assert invalid_target["reason"] == "invalid_hwnd"

    uipi = check_uipi_target(999, target_elevated=True, self_elevated=False)
    assert uipi["blocked"] is True and uipi["reason"] == "uipi_blocked"

    # Local action -> ZERO countdown popups
    local = assess_pre_action_risk(effect_class="local_edit", target="notes.txt", ring0_goal="edit notes")
    assert local.requires_countdown is False

    # External WhatsApp send to mismatched recipient -> 3s cancellable countdown + alignment warning
    ext = assess_pre_action_risk(
        effect_class="whatsapp_send",
        target="Unknown Stranger",
        ring0_goal="message Mom hello",
        countdown_s=3.0,
    )
    assert ext.requires_countdown is True
    assert ext.goal_aligned is False
    assert "3s" in ext.prompt

    send = assess_pre_action_risk(
        effect_class="send_message",
        target="Mom",
        ring0_goal="send a message to Mom",
        countdown_s=3.0,
    )
    assert send.requires_countdown is True

    # Cancelling aborts immediately
    cancel = threading.Event()
    cancel.set()
    cd = run_cancellable_countdown(ext, cancel_event=cancel)
    assert cd["proceed"] is False and cd["cancelled"] is True

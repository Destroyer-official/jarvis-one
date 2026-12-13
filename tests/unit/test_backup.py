"""Unit tests for the ZIP backup / restore module."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from jarvis_one.platform.backup import (
    BackupError,
    create_backup,
    inspect_backup,
    restore_backup,
)


def make_root(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "configs").mkdir(parents=True)
    (root / "data" / "db").mkdir(parents=True)
    (root / "data" / "logs").mkdir(parents=True)
    (root / "data" / "screenshots").mkdir(parents=True)
    (root / "data" / "corpus").mkdir(parents=True)
    (root / "models").mkdir(parents=True)

    (root / "configs" / "jarvis.yaml").write_text("app: {}\n", encoding="utf-8")
    (root / "data" / "db" / "assistant.db").write_bytes(b"sqlite")
    (root / "data" / "corpus" / "paper.md").write_text("paper", encoding="utf-8")
    (root / "data" / "logs" / "jarvis.log").write_text("noise", encoding="utf-8")
    (root / "data" / "screenshots" / "screen.png").write_bytes(b"png")
    (root / "models" / "weights.gguf").write_bytes(b"model")
    return root


# ── create ──────────────────────────────────────────────────────────────────

def test_backup_contains_configs_and_data(tmp_path):
    root = make_root(tmp_path)
    archive = tmp_path / "backup.zip"

    result = create_backup(archive, root=root)

    assert result["files"] > 0
    assert archive.exists()
    with zipfile.ZipFile(archive) as payload:
        names = set(payload.namelist())
        assert "configs/jarvis.yaml" in names
        assert "data/db/assistant.db" in names
        assert "data/corpus/paper.md" in names
        assert "backup-manifest.json" in names
        # runtime noise is excluded
        assert "data/logs/jarvis.log" not in names
        assert "data/screenshots/screen.png" not in names
        # models are opt-in
        assert "models/weights.gguf" not in names

        manifest = json.loads(payload.read("backup-manifest.json"))
        assert manifest["format"] == 1
        assert manifest["include_models"] is False


def test_backup_can_include_models_and_skip_corpus(tmp_path):
    root = make_root(tmp_path)
    archive = tmp_path / "full.zip"

    result = create_backup(archive, root=root, include_models=True, include_corpus=False)

    assert result["include_models"] is True
    with zipfile.ZipFile(archive) as payload:
        names = set(payload.namelist())
        assert "models/weights.gguf" in names
        assert "data/corpus/paper.md" not in names


def test_backup_default_path_lives_under_root(tmp_path):
    root = make_root(tmp_path)
    result = create_backup(root=root)
    assert Path(result["path"]).parent == root / "backups"
    assert Path(result["path"]).exists()


# ── inspect ─────────────────────────────────────────────────────────────────

def test_inspect_reports_manifest(tmp_path):
    root = make_root(tmp_path)
    archive = tmp_path / "backup.zip"
    create_backup(archive, root=root)

    info = inspect_backup(archive)
    assert info["files"] >= 2
    assert info["manifest"]["format"] == 1


def test_inspect_missing_archive(tmp_path):
    with pytest.raises(BackupError):
        inspect_backup(tmp_path / "missing.zip")


# ── restore ─────────────────────────────────────────────────────────────────

def test_restore_dry_run_reports_conflicts(tmp_path):
    root = make_root(tmp_path)
    archive = tmp_path / "backup.zip"
    create_backup(archive, root=root)

    preview = restore_backup(archive, root=root, dry_run=True)
    assert preview["dry_run"] is True
    assert preview["conflicts"] > 0


def test_restore_refuses_conflicts_without_force(tmp_path):
    root = make_root(tmp_path)
    archive = tmp_path / "backup.zip"
    create_backup(archive, root=root)

    with pytest.raises(BackupError, match="already exist"):
        restore_backup(archive, root=root)


def test_restore_force_rewrites_files(tmp_path):
    root = make_root(tmp_path)
    archive = tmp_path / "backup.zip"
    create_backup(archive, root=root)

    (root / "configs" / "jarvis.yaml").write_text("corrupted: true\n", encoding="utf-8")
    result = restore_backup(archive, root=root, force=True)

    assert result["files"] >= 2
    assert (root / "configs" / "jarvis.yaml").read_text(encoding="utf-8") == "app: {}\n"
    assert (root / "data" / "db" / "assistant.db").read_bytes() == b"sqlite"


def test_restore_into_fresh_root(tmp_path):
    root = make_root(tmp_path)
    archive = tmp_path / "backup.zip"
    create_backup(archive, root=root)

    fresh = tmp_path / "fresh"
    fresh.mkdir()
    restore_backup(archive, root=fresh)

    assert (fresh / "configs" / "jarvis.yaml").exists()
    assert (fresh / "data" / "db" / "assistant.db").exists()


# ── validation ──────────────────────────────────────────────────────────────

def test_restore_rejects_path_traversal(tmp_path):
    root = make_root(tmp_path)
    archive = tmp_path / "evil.zip"
    with zipfile.ZipFile(archive, "w") as payload:
        payload.writestr("../outside.txt", "nope")

    with pytest.raises(BackupError, match="unsafe archive member"):
        restore_backup(archive, root=root)


def test_restore_rejects_unexpected_members(tmp_path):
    root = make_root(tmp_path)
    archive = tmp_path / "strange.zip"
    with zipfile.ZipFile(archive, "w") as payload:
        payload.writestr("scripts/run.py", "print('hi')")

    with pytest.raises(BackupError, match="unexpected archive member"):
        restore_backup(archive, root=root)

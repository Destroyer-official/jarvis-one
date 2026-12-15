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


# ── integrity (sha256 manifest) ─────────────────────────────────────────────

def test_create_writes_sha256_manifest(tmp_path):
    import hashlib

    root = make_root(tmp_path)
    archive = tmp_path / "backup.zip"
    create_backup(archive, root=root)

    with zipfile.ZipFile(archive) as payload:
        manifest = json.loads(payload.read("backup-manifest.json"))
    assert manifest["integrity"] == "sha256"
    hashes = manifest["sha256"]
    expected = hashlib.sha256((root / "configs" / "jarvis.yaml").read_bytes()).hexdigest()
    assert hashes["configs/jarvis.yaml"] == expected
    assert hashes["data/db/assistant.db"] == hashlib.sha256(b"sqlite").hexdigest()


def _tamper_member(archive: Path, member: str, content: bytes) -> Path:
    tampered = archive.with_name(archive.stem + "-tampered.zip")
    with zipfile.ZipFile(archive) as src, zipfile.ZipFile(tampered, "w") as dst:
        for info in src.infolist():
            data = content if info.filename == member else src.read(info.filename)
            dst.writestr(info.filename, data)
    return tampered


def test_restore_aborts_on_hash_mismatch(tmp_path):
    root = make_root(tmp_path)
    archive = tmp_path / "backup.zip"
    create_backup(archive, root=root)
    tampered = _tamper_member(archive, "configs/jarvis.yaml", b"evil: true\n")

    fresh = tmp_path / "fresh"
    fresh.mkdir()
    with pytest.raises(BackupError, match="sha256 mismatch"):
        restore_backup(tampered, root=fresh)
    assert not (fresh / "configs" / "jarvis.yaml").exists()


def test_restore_dry_run_also_verifies(tmp_path):
    root = make_root(tmp_path)
    archive = tmp_path / "backup.zip"
    create_backup(archive, root=root)
    tampered = _tamper_member(archive, "data/db/assistant.db", b"evil")

    with pytest.raises(BackupError, match="sha256 mismatch"):
        restore_backup(tampered, root=root, dry_run=True)


def test_restore_legacy_backup_without_hashes(tmp_path):
    root = make_root(tmp_path)
    archive = tmp_path / "legacy.zip"
    with zipfile.ZipFile(archive, "w") as payload:
        payload.writestr("configs/jarvis.yaml", "app: {}\n")
        payload.writestr(
            "backup-manifest.json",
            json.dumps({"format": 1, "created": "2026-01-01", "files": 1}),
        )

    fresh = tmp_path / "fresh"
    fresh.mkdir()
    result = restore_backup(archive, root=fresh)
    assert result["verified"] is False
    assert (fresh / "configs" / "jarvis.yaml").exists()


def test_restore_reports_verified_and_snapshot(tmp_path):
    root = make_root(tmp_path)
    archive = tmp_path / "backup.zip"
    create_backup(archive, root=root)

    (root / "configs" / "jarvis.yaml").write_text("changed: true\n", encoding="utf-8")
    result = restore_backup(archive, root=root, force=True)

    assert result["verified"] is True
    snapshot = Path(result["safety_snapshot"])
    assert snapshot.exists()
    snap_info = inspect_backup(snapshot)
    assert snap_info["manifest"]["integrity"] == "sha256"
    # snapshot holds the pre-restore (changed) content
    with zipfile.ZipFile(snapshot) as payload:
        assert json.loads(payload.read("backup-manifest.json"))["sha256"]["configs/jarvis.yaml"]


def test_restore_fresh_root_takes_no_snapshot(tmp_path):
    root = make_root(tmp_path)
    archive = tmp_path / "backup.zip"
    create_backup(archive, root=root)

    fresh = tmp_path / "fresh2"
    fresh.mkdir()
    result = restore_backup(archive, root=fresh)
    assert result["safety_snapshot"] is None
    assert not (fresh / "backups").exists()

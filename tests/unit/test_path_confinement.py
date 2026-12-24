"""Path-confinement guards for system file copy/move (destructive ops)."""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from jarvis_one.platform import system_ops


def _setup(tmp_path):
    home = tmp_path / "home"
    (home / "src_dir").mkdir(parents=True)
    (home / "src_dir" / "file.txt").write_text("data", encoding="utf-8")
    (home / "dst_dir").mkdir()
    return home


def test_copy_refuses_home_root_destination(tmp_path):
    home = _setup(tmp_path)
    result = system_ops.copy_path(
        str(home / "src_dir" / "file.txt"), str(home), overwrite=True, home=home
    )
    assert result["ok"] is False
    assert "home directory itself" in result["reason"]
    assert (home / "src_dir" / "file.txt").exists()


def test_move_refuses_ancestor_destination_overwrite(tmp_path):
    home = _setup(tmp_path)
    result = system_ops.move_path(
        str(home / "src_dir" / "file.txt"), str(home), overwrite=True, home=home
    )
    assert result["ok"] is False
    assert (home / "src_dir" / "file.txt").exists()


def test_copy_into_own_subdirectory_refused(tmp_path):
    home = _setup(tmp_path)
    result = system_ops.copy_path(
        str(home / "src_dir"), str(home / "src_dir" / "inner"), home=home
    )
    assert result["ok"] is False
    assert not (home / "src_dir" / "inner").exists()


def test_copy_normal_still_works(tmp_path):
    home = _setup(tmp_path)
    result = system_ops.copy_path(
        str(home / "src_dir" / "file.txt"), str(home / "dst_dir" / "file.txt"), home=home
    )
    assert result["ok"] is True
    assert (home / "dst_dir" / "file.txt").read_text(encoding="utf-8") == "data"


def test_resolve_within_rejects_parent_traversal(tmp_path):
    home = tmp_path / "home"
    home.mkdir()

    resolved = system_ops._resolve_within("../outside.txt", home=home)

    assert resolved is None


def test_resolve_within_rejects_symlink_escape(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    with tempfile.TemporaryDirectory() as outside_dir:
        outside = Path(outside_dir)
        (outside / "secret.txt").write_text("secret", encoding="utf-8")
        try:
            (home / "link").symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                pytest.skip("Windows symlink privilege required")
            raise

        resolved = system_ops._resolve_within(str(home / "link" / "secret.txt"), home=home)

        assert resolved is None

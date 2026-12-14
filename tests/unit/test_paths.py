"""Tests for canonical path resolution (source checkout vs installed build)."""

from __future__ import annotations

from jarvis_one.platform import paths


def test_resolve_repo_root_honors_jarvis_home(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    assert paths.resolve_repo_root() == tmp_path.resolve()


def test_resolve_repo_root_defaults_to_checkout(monkeypatch):
    monkeypatch.delenv("JARVIS_HOME", raising=False)
    root = paths.resolve_repo_root()
    assert (root / "src" / "jarvis_one").is_dir()

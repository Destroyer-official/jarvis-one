"""Tests for the Phase 0 baseline audit helpers.

These are pure filesystem tests and do not require the AI stack.
Run:  artifacts\\venv\\Scripts\\python -m pytest tests -q
"""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _load_audit():
    spec = importlib.util.spec_from_file_location(
        "baseline_audit", ROOT / "scripts" / "dev" / "baseline_audit.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


audit = _load_audit()


def test_module_candidates_file_and_package():
    candidates = audit.module_candidates("pkg.mod")
    assert Path("pkg/mod.py") in candidates
    assert Path("pkg/mod/__init__.py") in candidates


def test_resolves_module_file(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text("", encoding="utf-8")
    assert audit.resolves("pkg.mod", [tmp_path]) is True


def test_resolves_package_init(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    assert audit.resolves("pkg", [tmp_path]) is True


def test_unresolved_module(tmp_path):
    assert audit.resolves("pkg.missing", [tmp_path]) is False


def test_search_roots_uses_project_root_for_src(tmp_path):
    base = tmp_path / "project" / "src"
    base.mkdir(parents=True)
    path = base / "core" / "thing.py"
    roots = audit.search_roots(base, path)
    assert roots[0] == tmp_path / "project"
    assert base not in roots

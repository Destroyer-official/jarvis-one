"""Red-team and unit tests for Gap #5: Strictly Scoped Unattended Temp Cleanup."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from jarvis_one.platform.auditlog import SecurityAuditLog
from jarvis_one.platform.paths import CONFIG_DIR, REPO_ROOT
from jarvis_one.platform.temp_cleanup_policy import (
    are_all_targets_jarvis_temp,
    audit_unattended_temp_cleanup,
    is_jarvis_scoped_temp_path,
)


@dataclass
class _DummyStep:
    id: int
    tool: str
    arguments: dict[str, Any] = field(default_factory=dict)
    safety: str = "dangerous"


def test_config_keeps_delete_approvals_enabled() -> None:
    cfg = yaml.safe_load((CONFIG_DIR / "jarvis.yaml").read_text(encoding="utf-8"))
    assert cfg["orchestrator"]["delete_only_approval"] is True
    assert cfg["whatsapp"]["require_delete_approval"] is True


def test_allows_jarvis_temp_and_pytest_ci_tmp_paths() -> None:
    temp_base = Path(tempfile.gettempdir())
    assert is_jarvis_scoped_temp_path(temp_base / "jarvis_test_123" / "foo.tmp") is True
    assert is_jarvis_scoped_temp_path(r"%TEMP%\jarvis_test_123\foo.tmp") is True
    assert is_jarvis_scoped_temp_path(r"$env:TEMP\jarvis_test_123\foo.tmp") is True
    assert is_jarvis_scoped_temp_path(r"artifacts\pytest-ci-tmp-foo\bar") is True
    assert is_jarvis_scoped_temp_path(REPO_ROOT / "artifacts" / "pytest-ci-tmp-foo" / "bar") is True


def test_rejects_temp_root_non_jarvis_temp_and_repo_or_user_paths() -> None:
    temp_base = Path(tempfile.gettempdir())
    assert is_jarvis_scoped_temp_path(temp_base) is False
    assert is_jarvis_scoped_temp_path(r"%TEMP%") is False
    assert is_jarvis_scoped_temp_path(temp_base / "other.txt") is False
    assert is_jarvis_scoped_temp_path(r"%TEMP%\other.txt") is False
    assert is_jarvis_scoped_temp_path(temp_base / "not_jarvis_123" / "foo.tmp") is False
    assert is_jarvis_scoped_temp_path(REPO_ROOT / "src" / "jarvis_one" / "platform" / "orchestrator.py") is False
    assert is_jarvis_scoped_temp_path("configs/jarvis.yaml") is False
    assert is_jarvis_scoped_temp_path(REPO_ROOT / "artifacts" / "other_dir" / "file.txt") is False
    assert is_jarvis_scoped_temp_path(Path.home() / "Documents" / "secrets.txt") is False
    assert is_jarvis_scoped_temp_path("") is False
    assert is_jarvis_scoped_temp_path(r"%TEMP%\jarvis_*") is False


def test_rejects_dotdot_traversal_escapes() -> None:
    assert is_jarvis_scoped_temp_path(r"%TEMP%\jarvis_test_123\..\other.txt") is False
    assert is_jarvis_scoped_temp_path(r"artifacts\pytest-ci-tmp-foo\..\..\src\jarvis_one\platform\orchestrator.py") is False
    assert is_jarvis_scoped_temp_path(r"artifacts\pytest-ci-tmp-foo\..\outside\secret.txt") is False


def test_rejects_symlink_and_junction_escapes() -> None:
    uid = uuid.uuid4().hex[:8]
    outside_dir = REPO_ROOT / "artifacts" / f"outside-victim-{uid}"
    inside_dir = REPO_ROOT / "artifacts" / f"pytest-ci-tmp-escape-{uid}"
    link_path = inside_dir / "escape_link"
    outside_dir.mkdir(parents=True, exist_ok=True)
    inside_dir.mkdir(parents=True, exist_ok=True)
    (outside_dir / "secret.txt").write_text("do-not-delete", encoding="utf-8")

    try:
        created = False
        if os.name == "nt":
            proc = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link_path), str(outside_dir)],
                capture_output=True,
                text=True,
                check=False,
            )
            created = proc.returncode == 0
        else:
            os.symlink(outside_dir, link_path, target_is_directory=True)
            created = True

        assert created, "Failed to create test junction/symlink"
        assert is_jarvis_scoped_temp_path(link_path) is False
        assert is_jarvis_scoped_temp_path(link_path / "secret.txt") is False
        assert are_all_targets_jarvis_temp(
            _DummyStep(id=1, tool="system.file_delete", arguments={"path": str(link_path / "secret.txt")})
        ) is False
    finally:
        if os.name == "nt" and link_path.exists():
            subprocess.run(["cmd", "/c", "rmdir", str(link_path)], capture_output=True, check=False)
        elif link_path.is_symlink():
            link_path.unlink(missing_ok=True)
        shutil.rmtree(inside_dir, ignore_errors=True)
        shutil.rmtree(outside_dir, ignore_errors=True)


def test_step_target_extraction_and_shell_guard() -> None:
    assert are_all_targets_jarvis_temp(
        _DummyStep(id=1, tool="system.file_trash", arguments={"path": r"%TEMP%\jarvis_test_123\foo.tmp"})
    ) is True
    assert are_all_targets_jarvis_temp(
        _DummyStep(id=2, tool="system.file_delete", arguments={"path": r"artifacts\pytest-ci-tmp-foo\bar"})
    ) is True
    assert are_all_targets_jarvis_temp(
        _DummyStep(id=3, tool="system.shell", arguments={"command": r"Remove-Item -Recurse -Force %TEMP%\jarvis_test_123\foo.tmp"})
    ) is True
    assert are_all_targets_jarvis_temp(
        _DummyStep(id=4, tool="system.shell", arguments={"command": "rm -rf artifacts/pytest-ci-tmp-foo/bar"})
    ) is True

    # Reject non-temp, chained, mixed, or arbitrary code execution delete steps.
    assert are_all_targets_jarvis_temp(
        _DummyStep(id=5, tool="system.shell", arguments={"command": r"del %TEMP%\other.txt"})
    ) is False
    assert are_all_targets_jarvis_temp(
        _DummyStep(
            id=6,
            tool="system.shell",
            arguments={"command": r"Remove-Item %TEMP%\jarvis_test_123\foo.tmp && Remove-Item configs\jarvis.yaml"},
        )
    ) is False
    assert are_all_targets_jarvis_temp(
        _DummyStep(
            id=7,
            tool="system.shell",
            arguments={"command": r"rm -rf %TEMP%\jarvis_test_123\foo.tmp configs\jarvis.yaml"},
        )
    ) is False
    assert are_all_targets_jarvis_temp(
        _DummyStep(
            id=8,
            tool="system.shell",
            arguments={"command": "python -c \"import os; os.remove('configs/jarvis.yaml')\""},
        )
    ) is False


def test_audit_unattended_temp_cleanup_logs_every_path() -> None:
    uid = uuid.uuid4().hex[:8]
    audit_dir = REPO_ROOT / "artifacts" / f"pytest-ci-tmp-audit-{uid}"
    audit_dir.mkdir(parents=True, exist_ok=True)
    try:
        log = SecurityAuditLog(audit_dir / "audit.jsonl")
        step = _DummyStep(
            id=9,
            tool="system.file_delete",
            arguments={"paths": [r"%TEMP%\jarvis_test_123\foo.tmp", r"artifacts\pytest-ci-tmp-foo\bar"]},
        )
        assert are_all_targets_jarvis_temp(step) is True
        records = audit_unattended_temp_cleanup(step, audit_log=log)
        assert len(records) == 2
        recent = log.query_recent(limit=10, source="temp_cleanup_policy")
        assert len(recent) == 2
        assert all(r["decision"] == "allow_unattended_temp" for r in recent)
    finally:
        shutil.rmtree(audit_dir, ignore_errors=True)

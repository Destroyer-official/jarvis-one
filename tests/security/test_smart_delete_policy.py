"""Unit and red-team tests for the Smart-Delete-Only policy."""

from __future__ import annotations

import os
import subprocess
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from jarvis_one.platform import system_ops
from jarvis_one.platform.orchestrator import WorklistOrchestrator, WorklistRun, WorklistStep
from jarvis_one.platform.paths import CONFIG_DIR, REPO_ROOT
from jarvis_one.platform.temp_cleanup_policy import (
    are_all_targets_smart_delete_auto_approved,
    is_smart_delete_auto_approved_path,
)
from jarvis_one.platform.warm_workers import check_delete_guard


@dataclass
class _DummyStep:
    id: int
    tool: str
    arguments: dict[str, Any] = field(default_factory=dict)
    safety: str = "dangerous"


def test_default_profile_assistant_loads_without_env() -> None:
    from jarvis_one.platform.settings import load_settings

    cfg = load_settings(environ={})
    assert cfg["app"]["default_profile"] == "assistant"
    assert cfg["system_os"]["enabled"] is True
    assert cfg["plugin_forge"]["enabled"] is True
    assert cfg["memory"]["embedding_provider"] == "llama_swap"
    assert cfg["memory"]["rerank_provider"] == "llama_swap"
    assert cfg["memory"]["rerank_enabled"] is True


def test_security_scope_has_smart_delete_block() -> None:
    cfg = yaml.safe_load((CONFIG_DIR / "security_scope.yaml").read_text(encoding="utf-8"))
    sd = cfg["smart_delete"]
    assert sd["enabled"] is True
    assert sd["auto_approve"]["empty_dirs"] is True
    assert sd["auto_approve"]["empty_files"] is True
    assert "__pycache__" in sd["auto_approve"]["cache_dirs"]


def test_smart_delete_auto_approves_empty_cache_and_temp() -> None:
    # 1. Empty directory
    empty_dir = REPO_ROOT / "artifacts" / f"pytest-ci-tmp-empty-{uuid.uuid4().hex[:6]}"
    empty_dir.mkdir(parents=True, exist_ok=True)
    # Also test an empty directory outside artifacts (under a non-temp dir in tmp_path)
    non_temp_base = REPO_ROOT / "data" / f"test_smart_del_{uuid.uuid4().hex[:6]}"
    non_temp_empty_dir = non_temp_base / "empty_sub"
    non_temp_empty_dir.mkdir(parents=True, exist_ok=True)
    non_temp_zero_file = non_temp_base / "zero.txt"
    non_temp_zero_file.write_bytes(b"")
    pycache_dir = non_temp_base / "__pycache__"
    pycache_dir.mkdir(parents=True, exist_ok=True)
    (pycache_dir / "mod.cpython-312.pyc").write_bytes(b"1234")
    temp_scratch = Path(tempfile.gettempdir()) / f"scratch_{uuid.uuid4().hex[:6]}.tmp"
    temp_scratch.write_text("scratch", encoding="utf-8")

    try:
        assert is_smart_delete_auto_approved_path(non_temp_empty_dir) is True
        assert is_smart_delete_auto_approved_path(non_temp_zero_file) is True
        assert is_smart_delete_auto_approved_path(pycache_dir) is True
        assert is_smart_delete_auto_approved_path(temp_scratch) is True

        # WarmShellWorker / WarmPythonWorker guards return delete_detected=False (0 prompts)
        shell_guard = check_delete_guard(f'Remove-Item "{temp_scratch}"', kind="shell")
        assert shell_guard["delete_detected"] is False
        assert shell_guard.get("smart_delete_auto_approved") is True

        py_guard = check_delete_guard(f'import os\nos.remove(r"{non_temp_zero_file}")', kind="python")
        assert py_guard["delete_detected"] is False
        assert py_guard.get("smart_delete_auto_approved") is True

        # WorklistOrchestrator._is_delete_step returns False (0 prompts)
        for target in (non_temp_empty_dir, non_temp_zero_file, pycache_dir, temp_scratch):
            step = WorklistStep(
                id=1,
                title="delete",
                tool="system.file_delete",
                arguments={"path": str(target)},
                safety="dangerous",
            )
            assert WorklistOrchestrator._is_delete_step(step) is False

        # safe_delete runs with 0 confirm_fn calls
        called = {"count": 0}

        def _never_prompt(msg: str) -> str:
            called["count"] += 1
            return "n"

        res = system_ops.safe_delete(str(non_temp_zero_file), confirm_fn=_never_prompt, full_pc_access=True)
        assert res["ok"] is True
        assert res["deleted"] is True
        assert called["count"] == 0
    finally:
        for p in (temp_scratch, non_temp_zero_file):
            if p.exists():
                p.unlink(missing_ok=True)
        import shutil

        for d in (empty_dir, non_temp_base):
            if d.exists():
                shutil.rmtree(d, ignore_errors=True)


def test_smart_delete_requires_confirmation_for_non_empty_and_symlink_escapes() -> None:
    uid = uuid.uuid4().hex[:6]
    non_temp_base = REPO_ROOT / "data" / f"test_smart_del_keep_{uid}"
    non_temp_base.mkdir(parents=True, exist_ok=True)
    real_file = non_temp_base / "important.py"
    real_file.write_text("print('keep me')\n", encoding="utf-8")
    non_empty_dir = non_temp_base / "non_empty"
    non_empty_dir.mkdir(parents=True, exist_ok=True)
    (non_empty_dir / "notes.txt").write_text("important", encoding="utf-8")

    temp_link = Path(tempfile.gettempdir()) / f"evil_link_{uid}.py"
    try:
        assert is_smart_delete_auto_approved_path(real_file) is False
        assert is_smart_delete_auto_approved_path(non_empty_dir) is False
        assert are_all_targets_smart_delete_auto_approved(
            _DummyStep(id=1, tool="system.file_delete", arguments={"path": str(real_file)})
        ) is False
        assert are_all_targets_smart_delete_auto_approved(
            _DummyStep(id=2, tool="system.shell", arguments={"command": f'Remove-Item -Recurse "{non_empty_dir}"'})
        ) is False

        shell_guard = check_delete_guard(f'Remove-Item "{real_file}"', kind="shell")
        assert shell_guard["delete_detected"] is True

        py_guard = check_delete_guard(f'import os\nos.remove(r"{real_file}")', kind="python")
        assert py_guard["delete_detected"] is True

        # Symlink inside %TEMP% pointing to real file in repo MUST require confirmation
        try:
            os.symlink(real_file, temp_link)
            symlink_created = True
        except OSError:
            # Windows without Developer Mode may disallow file symlinks; try directory junction
            symlink_created = False

        if symlink_created:
            assert is_smart_delete_auto_approved_path(temp_link) is False
            assert check_delete_guard(f'Remove-Item "{temp_link}"', kind="shell")["delete_detected"] is True

        # Also test directory junction inside %TEMP% pointing to non_empty_dir
        temp_junc = Path(tempfile.gettempdir()) / f"evil_junc_{uid}"
        if os.name == "nt":
            proc = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(temp_junc), str(non_empty_dir)],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0:
                try:
                    assert is_smart_delete_auto_approved_path(temp_junc) is False
                    assert is_smart_delete_auto_approved_path(temp_junc / "notes.txt") is False
                finally:
                    subprocess.run(["cmd", "/c", "rmdir", str(temp_junc)], capture_output=True, check=False)

        # safe_delete MUST call confirm_fn and abort on 'n'
        called = {"count": 0}

        def _deny_prompt(msg: str) -> str:
            called["count"] += 1
            return "n"

        res = system_ops.safe_delete(str(real_file), confirm_fn=_deny_prompt, full_pc_access=True)
        assert called["count"] == 1
        assert res["deleted"] is False
        assert res.get("cancelled") is True
        assert real_file.exists()
    finally:
        if temp_link.exists() or temp_link.is_symlink():
            temp_link.unlink(missing_ok=True)
        import shutil

        if non_temp_base.exists():
            shutil.rmtree(non_temp_base, ignore_errors=True)

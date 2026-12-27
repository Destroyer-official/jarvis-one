"""Unit tests for Wall 5b proactive watchers and daily digest engine."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from collections import namedtuple
from pathlib import Path
from unittest.mock import patch

import pytest

from jarvis_one.platform.proactive_watchers import (
    DOWNLOAD_CATEGORIES,
    apply_downloads_sort,
    build_daily_digest,
    check_disk_spikes,
    check_git_status_alerts,
    plan_downloads_sort,
)

DiskUsage = namedtuple("DiskUsage", ["total", "used", "free"])


def _write_aged_file(path: Path, content: str, age_seconds: float = 600.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    ts = time.time() - age_seconds
    os.utime(path, (ts, ts))
    return path


def test_download_categories_contains_required_keys() -> None:
    expected = {
        "images",
        "documents",
        "archives",
        "installers",
        "code",
        "audio",
        "video",
        "data",
        "other",
    }
    assert expected.issubset(DOWNLOAD_CATEGORIES.keys())


def test_plan_downloads_sort_categorizes_and_skips_unsafe_entries(tmp_path: Path) -> None:
    _write_aged_file(tmp_path / "photo.JPG", "img")
    _write_aged_file(tmp_path / "notes.pdf", "doc")
    _write_aged_file(tmp_path / "bundle.tar.gz", "arc")
    _write_aged_file(tmp_path / "setup.exe", "inst")
    _write_aged_file(tmp_path / "script.py", "code")
    _write_aged_file(tmp_path / "track.mp3", "aud")
    _write_aged_file(tmp_path / "clip.mp4", "vid")
    _write_aged_file(tmp_path / "table.csv", "data")
    _write_aged_file(tmp_path / "mystery.xyz", "other")

    # Partial downloads must be skipped even when old.
    _write_aged_file(tmp_path / "file.crdownload", "partial")
    _write_aged_file(tmp_path / "file.part", "partial")
    _write_aged_file(tmp_path / "file.TMP", "partial")

    # Too-new file must be skipped.
    _write_aged_file(tmp_path / "fresh.pdf", "fresh", age_seconds=10.0)

    # Directory must be skipped.
    (tmp_path / "existing_dir").mkdir()

    plan = plan_downloads_sort(tmp_path, min_age_seconds=300.0)
    by_name = {Path(item["src"]).name: item for item in plan}

    assert set(by_name.keys()) == {
        "photo.JPG",
        "notes.pdf",
        "bundle.tar.gz",
        "setup.exe",
        "script.py",
        "track.mp3",
        "clip.mp4",
        "table.csv",
        "mystery.xyz",
    }
    assert by_name["photo.JPG"]["category"] == "images"
    assert by_name["notes.pdf"]["category"] == "documents"
    assert by_name["bundle.tar.gz"]["category"] == "archives"
    assert by_name["setup.exe"]["category"] == "installers"
    assert by_name["script.py"]["category"] == "code"
    assert by_name["track.mp3"]["category"] == "audio"
    assert by_name["clip.mp4"]["category"] == "video"
    assert by_name["table.csv"]["category"] == "data"
    assert by_name["mystery.xyz"]["category"] == "other"
    assert all(item["size_bytes"] > 0 for item in plan)
    assert all(Path(item["dst"]).parent == tmp_path / item["category"] for item in plan)


def test_plan_downloads_sort_missing_dir_returns_empty(tmp_path: Path) -> None:
    assert plan_downloads_sort(tmp_path / "does_not_exist") == []


def test_apply_downloads_sort_dry_run_is_default_and_non_mutating(tmp_path: Path) -> None:
    src = _write_aged_file(tmp_path / "report.pdf", "hello")
    result = apply_downloads_sort(tmp_path, min_age_seconds=300.0)

    assert result["dry_run"] is True
    assert result["planned_count"] == 1
    assert result["moved_count"] == 0
    assert result["errors"] == []
    assert src.exists()
    assert not (tmp_path / "documents").exists()


def test_apply_downloads_sort_handles_collisions_and_skips_partials(tmp_path: Path) -> None:
    # Existing target files must never be overwritten.
    existing = _write_aged_file(tmp_path / "documents" / "report.pdf", "ORIGINAL")
    existing_one = _write_aged_file(tmp_path / "documents" / "report (1).pdf", "ORIGINAL_1")
    src = _write_aged_file(tmp_path / "report.pdf", "NEW_CONTENT")
    partial = _write_aged_file(tmp_path / "movie.mp4.crdownload", "IN_PROGRESS")

    result = apply_downloads_sort(tmp_path, dry_run=False, min_age_seconds=300.0)

    assert result["dry_run"] is False
    assert result["planned_count"] == 1
    assert result["moved_count"] == 1
    assert result["errors"] == []
    assert not src.exists()
    assert partial.exists()

    assert existing.read_text(encoding="utf-8") == "ORIGINAL"
    assert existing_one.read_text(encoding="utf-8") == "ORIGINAL_1"

    moved_dst = Path(result["moved"][0]["dst"])
    assert moved_dst == tmp_path / "documents" / "report (2).pdf"
    assert moved_dst.read_text(encoding="utf-8") == "NEW_CONTENT"
    assert result["moved"][0]["renamed_for_collision"] is True


def test_check_disk_spikes_thresholds_and_missing_path() -> None:
    gib = 1024**3
    usages = {
        "C:\\": DiskUsage(total=100 * gib, used=95 * gib, free=5 * gib),
        "D:\\": DiskUsage(total=100 * gib, used=88 * gib, free=12 * gib),
        "E:\\": DiskUsage(total=100 * gib, used=50 * gib, free=50 * gib),
    }

    def fake_disk_usage(path: str) -> DiskUsage:
        if path not in usages:
            raise OSError("missing mount")
        return usages[path]

    with patch.object(shutil, "disk_usage", side_effect=fake_disk_usage):
        alerts = check_disk_spikes(
            ["C:\\", "D:\\", "E:\\", "Z:\\"],
            warn_percent=85.0,
            critical_percent=92.0,
        )

    assert len(alerts) == 2
    assert alerts[0]["path"] == "C:\\"
    assert alerts[0]["severity"] == "critical"
    assert alerts[0]["used_percent"] == 95.0
    assert alerts[0]["free_gb"] == 5.0
    assert alerts[1]["path"] == "D:\\"
    assert alerts[1]["severity"] == "warning"
    assert alerts[1]["used_percent"] == 88.0


def test_check_git_status_alerts_with_mocked_git_and_gh(tmp_path: Path) -> None:
    runs = [
        {
            "status": "completed",
            "conclusion": "failure",
            "name": "CI",
            "databaseId": 101,
            "url": "https://example.invalid/runs/101",
        },
        {
            "status": "completed",
            "conclusion": "success",
            "name": "Lint",
            "databaseId": 102,
            "url": "https://example.invalid/runs/102",
        },
    ]

    def fake_run(cmd, cwd=None, capture_output=True, text=True, timeout=None):
        if cmd[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="main\n", stderr="")
        if cmd[:3] == ["git", "status", "--porcelain"]:
            return subprocess.CompletedProcess(
                cmd, 0, stdout=" M a.py\n?? b.py\n", stderr=""
            )
        if cmd[:3] == ["gh", "run", "list"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(runs), stderr="")
        raise AssertionError(f"Unexpected command: {cmd}")

    with (
        patch.object(shutil, "which", return_value="C:\\Program Files\\gh.exe"),
        patch.object(subprocess, "run", side_effect=fake_run),
    ):
        result = check_git_status_alerts(tmp_path, timeout_s=5.0)

    assert result["available"] is True
    assert result["branch"] == "main"
    assert result["dirty_count"] == 2
    assert result["dirty_files"] == [" M a.py", "?? b.py"]
    assert result["ci_available"] is True
    assert len(result["ci_runs"]) == 2
    assert result["ci_error"] is None
    kinds = {a["kind"] for a in result["alerts"]}
    assert kinds == {"git_dirty", "ci_failure"}


def test_check_git_status_alerts_missing_gh_fallback(tmp_path: Path) -> None:
    def fake_run(cmd, cwd=None, capture_output=True, text=True, timeout=None):
        if cmd[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="feat/wall5b\n", stderr="")
        if cmd[:3] == ["git", "status", "--porcelain"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        raise AssertionError(f"Unexpected command: {cmd}")

    with (
        patch.object(shutil, "which", return_value=None),
        patch.object(subprocess, "run", side_effect=fake_run),
    ):
        result = check_git_status_alerts(tmp_path)

    assert result["available"] is True
    assert result["branch"] == "feat/wall5b"
    assert result["dirty_count"] == 0
    assert result["ci_available"] is False
    assert result["ci_runs"] == []
    assert "not installed" in (result["ci_error"] or "")


def test_check_git_status_alerts_gh_offline_fallback(tmp_path: Path) -> None:
    def fake_run(cmd, cwd=None, capture_output=True, text=True, timeout=None):
        if cmd[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="main\n", stderr="")
        if cmd[:3] == ["git", "status", "--porcelain"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if cmd[:3] == ["gh", "run", "list"]:
            return subprocess.CompletedProcess(
                cmd, 1, stdout="", stderr="error connecting to api.github.com"
            )
        raise AssertionError(f"Unexpected command: {cmd}")

    with (
        patch.object(shutil, "which", return_value="/usr/bin/gh"),
        patch.object(subprocess, "run", side_effect=fake_run),
    ):
        result = check_git_status_alerts(tmp_path)

    assert result["available"] is True
    assert result["ci_available"] is False
    assert result["ci_runs"] == []
    assert "api.github.com" in (result["ci_error"] or "")


def test_check_git_status_alerts_missing_repo_dir(tmp_path: Path) -> None:
    result = check_git_status_alerts(tmp_path / "missing")
    assert result["available"] is False
    assert result["ci_available"] is False
    assert result["error"]


def test_build_daily_digest_morning_with_alerts_and_evening_clean() -> None:
    morning = build_daily_digest(
        "morning",
        disk_alerts=[
            {
                "path": "C:\\",
                "severity": "warning",
                "used_percent": 87.5,
                "free_gb": 12.4,
                "message": "Disk C:\\ is 87.5% full (12.40 GB free)",
            }
        ],
        git_alert={
            "available": True,
            "branch": "main",
            "dirty_count": 3,
            "ci_available": True,
            "ci_runs": [{"name": "CI", "conclusion": "failure"}],
        },
        goal_summary={"pending": 2, "running": 1, "completed": 4},
        downloads_pending=5,
    )
    assert "JARVIS Morning Digest" in morning
    assert "Disk [WARNING]: Disk C:\\ is 87.5% full (12.40 GB free)" in morning
    assert "main (3 dirty)" in morning
    assert "CI: 1/1 failing" in morning
    assert "Downloads: 5 file(s) ready to sort" in morning
    assert "pending=2, running=1, completed=4" in morning
    assert "All clear." not in morning

    evening = build_daily_digest(
        "evening",
        disk_alerts=[],
        git_alert={
            "available": True,
            "branch": "main",
            "dirty_count": 0,
            "ci_available": False,
            "ci_runs": [],
        },
        goal_summary="2 shipped today",
        downloads_pending=0,
    )
    assert "JARVIS Evening Digest" in evening
    assert "Disk: OK" in evening
    assert "main (0 dirty) | CI: unavailable" in evening
    assert "Downloads: clean" in evening
    assert "Goals: 2 shipped today" in evening
    assert "Status: All clear." in evening

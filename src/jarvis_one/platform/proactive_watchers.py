"""Proactive watchers and daily digest engine (Wall 5b).

Stdlib-only, non-destructive helpers for:
- Planning and safely applying Downloads folder organization (dry-run by default,
  collision-safe suffixing, never overwrites or deletes user files).
- Real disk usage spike detection via ``shutil.disk_usage``.
- Local Git branch/dirty status and optional ``gh`` CI run status (honestly reports
  ``ci_available: False`` when ``gh`` is missing, unauthenticated, or offline).
- Concise WhatsApp/HUD-friendly morning/evening status digests.
"""

from __future__ import annotations

import errno
import json
import os
import shutil
import subprocess
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

DOWNLOAD_CATEGORIES: dict[str, tuple[str, ...]] = {
    "images": (
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".svg",
        ".bmp",
        ".ico",
        ".tiff",
        ".tif",
        ".heic",
        ".heif",
        ".avif",
    ),
    "documents": (
        ".pdf",
        ".doc",
        ".docx",
        ".odt",
        ".rtf",
        ".txt",
        ".md",
        ".ppt",
        ".pptx",
        ".odp",
        ".epub",
    ),
    "archives": (
        ".zip",
        ".tar",
        ".gz",
        ".tgz",
        ".bz2",
        ".xz",
        ".7z",
        ".rar",
        ".zst",
    ),
    "installers": (
        ".exe",
        ".msi",
        ".msix",
        ".dmg",
        ".pkg",
        ".deb",
        ".rpm",
        ".appimage",
        ".apk",
        ".iso",
    ),
    "code": (
        ".py",
        ".js",
        ".ts",
        ".tsx",
        ".jsx",
        ".java",
        ".kt",
        ".c",
        ".cpp",
        ".h",
        ".hpp",
        ".cs",
        ".go",
        ".rs",
        ".rb",
        ".php",
        ".sh",
        ".ps1",
        ".bat",
        ".cmd",
        ".html",
        ".css",
        ".scss",
        ".sql",
    ),
    "audio": (
        ".mp3",
        ".wav",
        ".flac",
        ".aac",
        ".ogg",
        ".opus",
        ".m4a",
        ".wma",
    ),
    "video": (
        ".mp4",
        ".mkv",
        ".mov",
        ".avi",
        ".webm",
        ".flv",
        ".wmv",
        ".m4v",
    ),
    "data": (
        ".csv",
        ".tsv",
        ".json",
        ".jsonl",
        ".xml",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".parquet",
        ".feather",
        ".xlsx",
        ".xls",
        ".ods",
        ".db",
        ".sqlite",
        ".sqlite3",
    ),
    "other": (),
}

PARTIAL_DOWNLOAD_EXTENSIONS: frozenset[str] = frozenset({".crdownload", ".part", ".tmp"})

_EXT_TO_CATEGORY: dict[str, str] = {
    ext.lower(): category
    for category, exts in DOWNLOAD_CATEGORIES.items()
    for ext in exts
}

_FAILING_CI_CONCLUSIONS: frozenset[str] = frozenset(
    {"failure", "timed_out", "action_required", "startup_failure"}
)


def _categorize_extension(suffix: str) -> str:
    return _EXT_TO_CATEGORY.get(suffix.lower(), "other")


def _collision_candidate(dst: Path, index: int) -> Path:
    if index == 0:
        return dst
    return dst.with_name(f"{dst.stem} ({index}){dst.suffix}")


def _next_available_path(dst: Path, reserved: set[Path] | None = None) -> Path:
    """Return a non-colliding path using ``name (1).ext`` suffixing."""
    index = 0
    while True:
        candidate = _collision_candidate(dst, index)
        key = candidate.resolve(strict=False)
        if not candidate.exists() and (reserved is None or key not in reserved):
            return candidate
        index += 1


def _safe_move_no_overwrite(src: Path, desired_dst: Path) -> tuple[Path, bool]:
    """Move ``src`` to ``desired_dst`` (or suffixed variant) without overwriting.

    Returns ``(actual_dst, renamed_for_collision)``.
    """
    desired_dst.parent.mkdir(parents=True, exist_ok=True)
    index = 0
    while True:
        candidate = _collision_candidate(desired_dst, index)
        if candidate.exists():
            index += 1
            continue

        # Prefer atomic hardlink + unlink so existing targets can never be replaced.
        try:
            os.link(src, candidate)
        except FileExistsError:
            index += 1
            continue
        except OSError as exc:
            # Cross-device or filesystem without hardlink support: exclusive-create copy.
            if exc.errno not in (
                errno.EXDEV,
                errno.EPERM,
                errno.ENOTSUP,
                getattr(errno, "EOPNOTSUPP", errno.ENOTSUP),
                errno.EACCES,
                errno.EINVAL,
                errno.EMLINK,
            ):
                raise
            return _safe_copy_then_unlink(src, desired_dst, start_index=index)

        try:
            src.unlink()
        except OSError:
            # Keep src intact and remove the extra link we just created.
            try:
                candidate.unlink()
            except OSError:
                pass
            raise
        return candidate, index > 0


def _safe_copy_then_unlink(src: Path, desired_dst: Path, *, start_index: int = 0) -> tuple[Path, bool]:
    """Fallback move using exclusive creation (``'xb'``), size verification, then unlink."""
    index = start_index
    while True:
        candidate = _collision_candidate(desired_dst, index)
        try:
            with src.open("rb") as f_in, candidate.open("xb") as f_out:
                shutil.copyfileobj(f_in, f_out)
        except FileExistsError:
            index += 1
            continue
        except OSError:
            if candidate.exists():
                try:
                    candidate.unlink()
                except OSError:
                    pass
            raise

        try:
            shutil.copystat(src, candidate)
        except OSError:
            pass

        if candidate.stat().st_size != src.stat().st_size:
            try:
                candidate.unlink()
            except OSError:
                pass
            raise OSError(f"Size mismatch while moving {src} to {candidate}")

        src.unlink()
        return candidate, index > 0


def plan_downloads_sort(
    downloads_dir: Path | str,
    *,
    min_age_seconds: float = 300.0,
) -> list[dict[str, Any]]:
    """Build an exact non-destructive move plan for top-level files in ``downloads_dir``.

    Skips directories, symlinks, partial downloads (``.crdownload``, ``.part``, ``.tmp``),
    and files newer than ``min_age_seconds``.
    """
    root = Path(downloads_dir)
    if not root.is_dir():
        return []

    now = time.time()
    min_age = max(0.0, float(min_age_seconds))
    reserved: set[Path] = set()
    plan: list[dict[str, Any]] = []

    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []

    for entry in entries:
        try:
            if entry.is_symlink() or not entry.is_file():
                continue
            if entry.suffix.lower() in PARTIAL_DOWNLOAD_EXTENSIONS:
                continue
            st = entry.stat()
        except OSError:
            continue

        if (now - st.st_mtime) < min_age:
            continue

        category = _categorize_extension(entry.suffix)
        desired_dst = root / category / entry.name
        dst = _next_available_path(desired_dst, reserved=reserved)
        reserved.add(dst.resolve(strict=False))

        plan.append(
            {
                "src": str(entry),
                "dst": str(dst),
                "category": category,
                "size_bytes": int(st.st_size),
            }
        )

    return plan


def apply_downloads_sort(
    downloads_dir: Path | str,
    *,
    dry_run: bool = True,
    min_age_seconds: float = 300.0,
) -> dict[str, Any]:
    """Sort top-level Downloads files safely. Dry-run by default; never overwrites."""
    root = Path(downloads_dir)
    plan = plan_downloads_sort(root, min_age_seconds=min_age_seconds)

    if dry_run:
        return {
            "downloads_dir": str(root),
            "dry_run": True,
            "planned_count": len(plan),
            "moved_count": 0,
            "skipped_count": 0,
            "errors": [],
            "plan": plan,
            "moved": [],
        }

    moved: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    skipped_count = 0

    for item in plan:
        src = Path(item["src"])
        base_dst = root / item["category"] / src.name
        try:
            if src.is_symlink() or not src.is_file():
                skipped_count += 1
                continue
            actual_dst, renamed = _safe_move_no_overwrite(src, base_dst)
            moved.append(
                {
                    "src": str(src),
                    "dst": str(actual_dst),
                    "category": item["category"],
                    "size_bytes": item["size_bytes"],
                    "renamed_for_collision": renamed,
                }
            )
        except OSError as exc:
            errors.append({"src": str(src), "dst": str(base_dst), "error": str(exc)})

    return {
        "downloads_dir": str(root),
        "dry_run": False,
        "planned_count": len(plan),
        "moved_count": len(moved),
        "skipped_count": skipped_count,
        "errors": errors,
        "plan": plan,
        "moved": moved,
    }


def _default_disk_paths() -> list[str]:
    if os.name == "nt":
        if hasattr(os, "listdrives"):
            try:
                drives = list(os.listdrives())
                if drives:
                    return drives
            except OSError:
                pass
        anchor = Path.cwd().anchor or Path.home().anchor or "C:\\"
        return [anchor]
    return ["/"]


def check_disk_spikes(
    paths: Sequence[str] | None = None,
    *,
    warn_percent: float = 85.0,
    critical_percent: float = 92.0,
) -> list[dict[str, Any]]:
    """Inspect real disk usage via ``shutil.disk_usage`` and return threshold alerts."""
    targets = list(paths) if paths is not None else _default_disk_paths()
    warn_pct = float(warn_percent)
    crit_pct = float(critical_percent)
    alerts: list[dict[str, Any]] = []
    seen: set[str] = set()

    for raw in targets:
        path_str = str(raw)
        if not path_str or path_str in seen:
            continue
        seen.add(path_str)

        try:
            usage = shutil.disk_usage(path_str)
        except OSError:
            continue

        if usage.total <= 0:
            continue

        used_pct = (usage.used / usage.total) * 100.0
        if used_pct >= crit_pct:
            severity = "critical"
            threshold = crit_pct
        elif used_pct >= warn_pct:
            severity = "warning"
            threshold = warn_pct
        else:
            continue

        free_gb = round(usage.free / (1024**3), 2)
        used_gb = round(usage.used / (1024**3), 2)
        total_gb = round(usage.total / (1024**3), 2)
        alerts.append(
            {
                "path": path_str,
                "severity": severity,
                "used_percent": round(used_pct, 2),
                "free_gb": free_gb,
                "used_gb": used_gb,
                "total_gb": total_gb,
                "threshold_percent": threshold,
                "message": (
                    f"Disk {path_str} is {used_pct:.1f}% full ({free_gb:.2f} GB free)"
                ),
            }
        )

    return alerts


def check_git_status_alerts(
    repo_dir: Path | str,
    *,
    timeout_s: float = 10.0,
) -> dict[str, Any]:
    """Check current Git branch, dirty file count, and optional GitHub Actions runs."""
    repo_path = Path(repo_dir)
    base: dict[str, Any] = {
        "available": False,
        "repo_dir": str(repo_path),
        "branch": None,
        "dirty_count": 0,
        "dirty_files": [],
        "ci_available": False,
        "ci_runs": [],
        "ci_error": None,
        "alerts": [],
        "error": None,
    }

    if not repo_path.is_dir():
        base["error"] = f"Repository directory not found: {repo_path}"
        return base

    timeout = max(0.5, float(timeout_s))

    try:
        branch_res = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=str(repo_path),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
        base["error"] = f"git unavailable: {exc}"
        return base

    if branch_res.returncode != 0:
        detail = (branch_res.stderr or branch_res.stdout or "").strip()
        base["error"] = detail or f"git rev-parse exited with {branch_res.returncode}"
        return base

    branch = branch_res.stdout.strip() or "HEAD"

    dirty_files: list[str] = []
    try:
        status_res = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(repo_path),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if status_res.returncode == 0:
            dirty_files = [ln.rstrip("\r\n") for ln in status_res.stdout.splitlines() if ln.strip()]
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
        base["error"] = f"git status failed: {exc}"
        return base

    alerts: list[dict[str, Any]] = []
    if dirty_files:
        alerts.append(
            {
                "kind": "git_dirty",
                "severity": "info",
                "message": f"{len(dirty_files)} uncommitted change(s) on {branch}",
            }
        )

    ci_available = False
    ci_runs: list[dict[str, Any]] = []
    ci_error: str | None = None

    if shutil.which("gh") is None:
        ci_error = "gh CLI not installed"
    else:
        try:
            gh_res = subprocess.run(
                [
                    "gh",
                    "run",
                    "list",
                    "-L",
                    "3",
                    "--json",
                    "status,conclusion,name,databaseId,url",
                ],
                cwd=str(repo_path),
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            if gh_res.returncode != 0:
                detail = (gh_res.stderr or gh_res.stdout or "").strip()
                ci_error = detail or f"gh run list exited with {gh_res.returncode}"
            else:
                parsed = json.loads(gh_res.stdout or "[]")
                if isinstance(parsed, list):
                    ci_available = True
                    ci_runs = [item for item in parsed if isinstance(item, dict)]
                else:
                    ci_error = "unexpected gh JSON output"
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError, json.JSONDecodeError) as exc:
            ci_error = str(exc)

    for run in ci_runs:
        conclusion = str(run.get("conclusion") or "").lower()
        if conclusion in _FAILING_CI_CONCLUSIONS:
            name = str(run.get("name") or "workflow")
            alerts.append(
                {
                    "kind": "ci_failure",
                    "severity": "warning",
                    "name": name,
                    "conclusion": conclusion,
                    "database_id": run.get("databaseId"),
                    "url": run.get("url"),
                    "message": f"CI '{name}' ended with {conclusion}",
                }
            )

    return {
        "available": True,
        "repo_dir": str(repo_path),
        "branch": branch,
        "dirty_count": len(dirty_files),
        "dirty_files": dirty_files,
        "ci_available": ci_available,
        "ci_runs": ci_runs,
        "ci_error": ci_error,
        "alerts": alerts,
        "error": None,
    }


def _format_goal_summary(goal_summary: Any) -> str:
    if isinstance(goal_summary, str):
        return goal_summary.strip()
    if isinstance(goal_summary, Mapping):
        preferred = ("pending", "running", "active", "completed", "done", "failed")
        parts = [f"{k}={goal_summary[k]}" for k in preferred if k in goal_summary]
        if not parts:
            parts = [f"{k}={v}" for k, v in list(goal_summary.items())[:5]]
        return ", ".join(parts)
    if isinstance(goal_summary, Sequence):
        return f"{len(goal_summary)} item(s)"
    return str(goal_summary).strip()


def build_daily_digest(
    period: str = "morning",
    *,
    disk_alerts: Sequence[Mapping[str, Any]] | None = None,
    git_alert: Mapping[str, Any] | None = None,
    goal_summary: Any = None,
    downloads_pending: int = 0,
) -> str:
    """Build a concise WhatsApp/HUD-friendly morning or evening status digest."""
    clean_period = (period or "morning").strip().lower()
    title = f"JARVIS {clean_period.capitalize()} Digest"

    lines = [title]
    has_attention = False

    # Disk status
    disk_list = list(disk_alerts or ())
    if disk_list:
        has_attention = True
        for alert in disk_list:
            sev = str(alert.get("severity") or "warning").upper()
            msg = str(alert.get("message") or "").strip()
            if not msg:
                path = alert.get("path", "?")
                pct = alert.get("used_percent", "?")
                free_gb = alert.get("free_gb", "?")
                msg = f"{path} {pct}% full ({free_gb} GB free)"
            lines.append(f"- Disk [{sev}]: {msg}")
    else:
        lines.append("- Disk: OK")

    # Git / CI status
    if git_alert is not None:
        if not git_alert.get("available"):
            err = str(git_alert.get("error") or "unavailable").strip()
            lines.append(f"- Git: unavailable ({err})")
        else:
            branch = str(git_alert.get("branch") or "HEAD")
            dirty = int(git_alert.get("dirty_count") or 0)
            if dirty > 0:
                has_attention = True
            git_part = f"{branch} ({dirty} dirty)"
            if git_alert.get("ci_available"):
                runs = list(git_alert.get("ci_runs") or ())
                failing = sum(
                    1
                    for r in runs
                    if isinstance(r, Mapping)
                    and str(r.get("conclusion") or "").lower() in _FAILING_CI_CONCLUSIONS
                )
                if failing > 0:
                    has_attention = True
                    git_part += f" | CI: {failing}/{len(runs)} failing"
                else:
                    git_part += f" | CI: {len(runs)} recent OK"
            else:
                git_part += " | CI: unavailable"
            lines.append(f"- Git: {git_part}")

    # Downloads pending
    pending = max(0, int(downloads_pending or 0))
    if pending > 0:
        has_attention = True
        lines.append(f"- Downloads: {pending} file(s) ready to sort")
    else:
        lines.append("- Downloads: clean")

    # Goals summary
    if goal_summary is not None:
        formatted = _format_goal_summary(goal_summary)
        if formatted:
            lines.append(f"- Goals: {formatted}")

    if not has_attention:
        lines.append("Status: All clear.")

    return "\n".join(lines)


__all__ = [
    "DOWNLOAD_CATEGORIES",
    "PARTIAL_DOWNLOAD_EXTENSIONS",
    "apply_downloads_sort",
    "build_daily_digest",
    "check_disk_spikes",
    "check_git_status_alerts",
    "plan_downloads_sort",
]

"""
Backup and restore for JARVIS ONE runtime state.

A backup is a ZIP containing:
  * `configs/` — configuration (secrets live in `.env`, not here);
  * `data/` — memory databases, semantic store and corpus (logs, caches,
    screenshots and temporary files are excluded);
  * `models/` only when `include_models=True` (large).

Restore is deliberately conservative: it validates every archive member,
refuses to overwrite existing files unless `force=True`, and extracts through a
temporary directory before copying into place.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from .paths import DATA_DIR, MODELS_DIR, REPO_ROOT

_EXCLUDED_DIRS = {"__pycache__", "logs", "screenshots", ".pytest_cache", "cache", "tmp"}
_EXCLUDED_SUFFIXES = {".tmp", ".pyc", ".pyo", ".log"}
_ALLOWED_PREFIXES = ("configs/", "data/", "models/")


class BackupError(RuntimeError):
    """Backup or restore could not proceed safely."""


def _iter_files(base: Path, *, skip_corpus: bool = False) -> Iterable[Path]:
    if not base.exists():
        return
    for path in base.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(base)
        if any(part in _EXCLUDED_DIRS for part in relative.parts):
            continue
        if path.suffix.lower() in _EXCLUDED_SUFFIXES:
            continue
        if skip_corpus and relative.parts and relative.parts[0] == "corpus":
            continue
        yield path


def create_backup(
    output: str | Path | None = None,
    *,
    root: str | Path = REPO_ROOT,
    include_models: bool = False,
    include_corpus: bool = True,
) -> dict[str, Any]:
    """Create a ZIP backup and return a summary."""
    root_path = Path(root).resolve()
    data_dir = root_path / Path(DATA_DIR).relative_to(REPO_ROOT)
    models_dir = root_path / Path(MODELS_DIR).relative_to(REPO_ROOT)
    config_dir = root_path / "configs"

    timestamp = time.strftime("%Y%m%d-%H%M%S")
    destination = Path(output) if output else root_path / "backups" / f"jarvis-backup-{timestamp}.zip"
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".part")

    included: list[str] = []
    with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for source in (config_dir, data_dir):
            for path in _iter_files(source, skip_corpus=not include_corpus):
                archive.write(path, path.relative_to(root_path).as_posix())
                included.append(path.relative_to(root_path).as_posix())
        if include_models:
            for path in _iter_files(models_dir):
                archive.write(path, path.relative_to(root_path).as_posix())
                included.append(path.relative_to(root_path).as_posix())

        manifest = {
            "format": 1,
            "created": datetime.now(timezone.utc).isoformat(),
            "include_models": include_models,
            "include_corpus": include_corpus,
            "files": len(included),
        }
        archive.writestr("backup-manifest.json", json.dumps(manifest, indent=2))

    temporary.replace(destination)
    return {
        "path": str(destination),
        "files": len(included),
        "bytes": destination.stat().st_size,
        "include_models": include_models,
        "include_corpus": include_corpus,
    }


def _safe_members(archive: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    members: list[zipfile.ZipInfo] = []
    for info in archive.infolist():
        name = info.filename.replace("\\", "/")
        if name.startswith("/") or ".." in Path(name).parts or ":" in name.split("/")[0]:
            raise BackupError(f"unsafe archive member: {info.filename!r}")
        if name == "backup-manifest.json":
            continue
        if not name.startswith(_ALLOWED_PREFIXES):
            raise BackupError(f"unexpected archive member: {info.filename!r}")
        members.append(info)
    return members


def restore_backup(
    archive_path: str | Path,
    *,
    root: str | Path = REPO_ROOT,
    force: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Restore a backup into `root` (validation + conflict checks first)."""
    source = Path(archive_path)
    if not source.exists():
        raise BackupError(f"backup not found: {source}")
    root_path = Path(root).resolve()

    with zipfile.ZipFile(source) as archive:
        members = _safe_members(archive)
        conflicts = [
            member.filename
            for member in members
            if (root_path / member.filename).exists()
        ]
        if dry_run:
            return {
                "archive": str(source),
                "files": len(members),
                "conflicts": len(conflicts),
                "dry_run": True,
            }
        if conflicts and not force:
            preview = ", ".join(conflicts[:5])
            raise BackupError(
                f"{len(conflicts)} file(s) already exist (e.g. {preview}); "
                "pass force=True to overwrite"
            )

        with tempfile.TemporaryDirectory(prefix="jarvis-restore-") as temp:
            temp_path = Path(temp)
            archive.extractall(temp_path, members=members)
            for folder in ("configs", "data", "models"):
                src = temp_path / folder
                if not src.exists():
                    continue
                target = root_path / folder
                target.mkdir(parents=True, exist_ok=True)
                shutil.copytree(src, target, dirs_exist_ok=True)

    return {
        "archive": str(source),
        "files": len(members),
        "conflicts": len(conflicts),
        "root": str(root_path),
    }


def inspect_backup(archive_path: str | Path) -> dict[str, Any]:
    """Return the manifest and member count without extracting."""
    source = Path(archive_path)
    if not source.exists():
        raise BackupError(f"backup not found: {source}")
    with zipfile.ZipFile(source) as archive:
        members = _safe_members(archive)
        manifest: Optional[dict[str, Any]] = None
        if "backup-manifest.json" in archive.namelist():
            try:
                manifest = json.loads(archive.read("backup-manifest.json"))
            except json.JSONDecodeError:
                manifest = None
    return {"archive": str(source), "files": len(members), "manifest": manifest}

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

import hashlib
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


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sha256_stream(stream: Any) -> str:
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(chunk)
    return digest.hexdigest()


def _verify_hashes(archive: zipfile.ZipFile, members: list[zipfile.ZipInfo], manifest: dict[str, Any]) -> bool:
    """Verify member SHA-256 hashes against the manifest.

    Returns False for legacy archives without a sha256 map (restore proceeds,
    reported as unverified). Raises BackupError on any mismatch — before any
    file is touched.
    """
    hashes = manifest.get("sha256") if isinstance(manifest, dict) else None
    if not hashes:
        return False
    names = {m.filename.replace("\\", "/") for m in members}
    if set(hashes) != names:
        raise BackupError(
            "backup integrity failed: manifest entries do not match archive members "
            f"(missing={sorted(names - set(hashes))[:3]}, extra={sorted(set(hashes) - names)[:3]})"
        )
    for member in members:
        name = member.filename.replace("\\", "/")
        try:
            with archive.open(member) as handle:
                actual = _sha256_stream(handle)
        except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
            raise BackupError(f"backup integrity check failed reading {name!r}: {exc}") from exc
        if actual.lower() != str(hashes[name]).lower():
            raise BackupError(f"sha256 mismatch for {name!r}: restore aborted")
    return True


def _read_manifest(archive: zipfile.ZipFile) -> dict[str, Any]:
    try:
        raw = archive.read("backup-manifest.json")
        payload = json.loads(raw)
        return payload if isinstance(payload, dict) else {}
    except Exception:  # noqa: BLE001 - missing/corrupt manifest = legacy archive
        return {}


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
    hashes: dict[str, str] = {}
    with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for source in (config_dir, data_dir):
            for path in _iter_files(source, skip_corpus=not include_corpus):
                rel = path.relative_to(root_path).as_posix()
                archive.write(path, rel)
                included.append(rel)
                hashes[rel] = _sha256(path)
        if include_models:
            for path in _iter_files(models_dir):
                rel = path.relative_to(root_path).as_posix()
                archive.write(path, rel)
                included.append(rel)
                hashes[rel] = _sha256(path)

        manifest = {
            "format": 1,
            "created": datetime.now(timezone.utc).isoformat(),
            "include_models": include_models,
            "include_corpus": include_corpus,
            "files": len(included),
            "integrity": "sha256",
            "sha256": hashes,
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
    safety_snapshot: bool = True,
) -> dict[str, Any]:
    """Restore a backup into `root` (validation + integrity + conflicts first).

    When hashes are present in the manifest they are verified before anything
    is touched (mismatch aborts). Forced restores that would overwrite live
    files first take a safety snapshot under `backups/`; pass
    safety_snapshot=False to skip it. Note the snapshot preserves overwritten
    files; rollback via `restore --force` merges and does not delete files a
    failed restore added.
    """
    source = Path(archive_path)
    if not source.exists():
        raise BackupError(f"backup not found: {source}")
    root_path = Path(root).resolve()

    with zipfile.ZipFile(source) as archive:
        members = _safe_members(archive)
        manifest = _read_manifest(archive)
        verified = _verify_hashes(archive, members, manifest)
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
                "verified": verified,
                "dry_run": True,
            }
        if conflicts and not force:
            preview = ", ".join(conflicts[:5])
            raise BackupError(
                f"{len(conflicts)} file(s) already exist (e.g. {preview}); "
                "pass force=True to overwrite"
            )

        snapshot_path: Optional[str] = None
        if force and conflicts and safety_snapshot:
            stamp = time.strftime("%Y%m%d-%H%M%S")
            dest = root_path / "backups" / f"pre-restore-{stamp}.zip"
            counter = 1
            while dest.exists():
                dest = root_path / "backups" / f"pre-restore-{stamp}-{counter}.zip"
                counter += 1
            try:
                snap = create_backup(
                    dest,
                    root=root_path,
                    include_models=any(
                        m.filename.replace("\\", "/").startswith("models/") for m in members
                    ),
                )
            except (OSError, BackupError) as exc:
                raise BackupError(
                    f"pre-restore safety snapshot failed, restore aborted: {exc}"
                ) from exc
            snapshot_path = str(snap["path"])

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
        "verified": verified,
        "safety_snapshot": snapshot_path,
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

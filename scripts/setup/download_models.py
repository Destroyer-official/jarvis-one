"""Download and verify JARVIS ONE's local specialist models from configs/model_manifest.json.

Usage examples:
    python scripts/setup/download_models.py --list
    python scripts/setup/download_models.py --profile standard --dry-run
    python scripts/setup/download_models.py --profile minimal
    python scripts/setup/download_models.py --profile full --verify
"""

from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
import json
import shutil
import sys
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
MANIFEST_PATH = REPO_ROOT / "configs" / "model_manifest.json"


def load_manifest() -> dict[str, Any]:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def _verified(path: Path, spec: dict[str, Any]) -> bool:
    if not path.is_file() or not path.stat().st_size:
        return False
    if not spec.get("sha256"):
        return True
    if spec.get("bytes") and path.stat().st_size != spec["bytes"]:
        return False
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest() == spec["sha256"]


def _download_ranges(spec: dict[str, Any], tmp: Path) -> None:
    """Bound transfer memory and retry transient failures one byte range at a time."""
    size = spec["bytes"]
    chunk_size = 16 * 1024 * 1024
    with tmp.open("wb") as out:
        out.truncate(size)

    def fetch(start: int) -> None:
        end = min(start + chunk_size, size) - 1
        request = urllib.request.Request(spec["url"], headers={
            "User-Agent": "jarvis-one-setup/1.0", "Range": f"bytes={start}-{end}",
        })
        for attempt in range(3):
            try:
                with urllib.request.urlopen(request, timeout=60) as response, tmp.open("r+b") as out:
                    if response.headers.get("Content-Range") != f"bytes {start}-{end}/{size}":
                        raise ValueError("Unexpected byte range from model server")
                    out.seek(start)
                    remaining = end - start + 1
                    while remaining:
                        block = response.read(min(remaining, 1024 * 1024))
                        if not block:
                            raise OSError("Incomplete model range")
                        out.write(block)
                        remaining -= len(block)
                return
            except OSError:
                if attempt == 2:
                    raise
                time.sleep(2 ** attempt)

    with ThreadPoolExecutor(max_workers=3) as workers:
        for index, _ in enumerate(workers.map(fetch, range(0, size, chunk_size)), 1):
            if index % 8 == 0:
                print(f"[PROGRESS] {index * chunk_size * 100 // size}%", flush=True)


def _download_http(spec: dict[str, Any], target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    required = int(spec.get("bytes") or 0)
    if required > 0:
        try:
            usage = shutil.disk_usage(target.parent)
            reserve_bytes = 1024 * 1024 * 1024
            if usage.free <= reserve_bytes + required:
                raise ValueError(
                    f"Insufficient disk space before download: free={usage.free}, "
                    f"required={required + reserve_bytes}"
                )
        except OSError as exc:
            raise ValueError(f"Unable to inspect disk space before download: {exc}") from exc
    req = urllib.request.Request(spec["url"], headers={"User-Agent": "jarvis-one-setup/1.0"})
    with tempfile.TemporaryDirectory(dir=target.parent) as stage:
        tmp = Path(stage) / "artifact"
        if spec.get("sha256") and spec.get("bytes", 0) > 128 * 1024 * 1024:
            _download_ranges(spec, tmp)
        else:
            with urllib.request.urlopen(req, timeout=120) as resp, tmp.open("wb") as out:
                shutil.copyfileobj(resp, out, length=1024 * 1024)
        if not _verified(tmp, spec):
            raise ValueError(f"Download failed integrity check for {target.name}")
        tmp.replace(target)


def _ollama_present(model: str) -> bool:
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=3) as response:
            return any(item.get("name") == model for item in json.load(response).get("models", []))
    except (OSError, ValueError):
        return False


def _download_hf_file(repo_id: str, remote_path: str, target: Path) -> None:
    from huggingface_hub import hf_hub_download

    target.parent.mkdir(parents=True, exist_ok=True)
    if "/" not in remote_path:
        cached = Path(
            hf_hub_download(repo_id=repo_id, filename=remote_path, local_dir=str(target.parent))
        )
    else:
        cached = Path(hf_hub_download(repo_id=repo_id, filename=remote_path))
    if cached.resolve() != target.resolve():
        shutil.copy2(cached, target)


def _download_hf_snapshot(repo_id: str, target_dir: Path) -> None:
    from huggingface_hub import snapshot_download

    target_dir.mkdir(parents=True, exist_ok=True)
    snapshot_download(repo_id=repo_id, local_dir=str(target_dir))


def _check_entry(entry: dict[str, Any]) -> tuple[bool, list[str]]:
    missing: list[str] = []
    source = entry["source"]
    if source == "ollama":
        if not _ollama_present(entry["model"]):
            missing.append(entry["model"])
    elif source == "huggingface_snapshot":
        target_dir = REPO_ROOT / entry["local_dir"]
        if not target_dir.is_dir() or not any(target_dir.iterdir()):
            missing.append(entry["local_dir"])
    else:
        for f in entry.get("files") or []:
            p = REPO_ROOT / f["local"]
            if not _verified(p, f):
                missing.append(f["local"])
    return (not missing), missing


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Download/verify JARVIS ONE models.")
    parser.add_argument("--profile", choices=["minimal", "standard", "full"], default="standard")
    parser.add_argument("--only", nargs="*", help="Download only specific model IDs from model_manifest.json.")
    parser.add_argument("--list", action="store_true", help="List manifest entries and exit.")
    parser.add_argument("--verify", action="store_true", help="Check whether selected models are present on disk.")
    parser.add_argument("--dry-run", action="store_true", help="Print actions without downloading.")
    args = parser.parse_args(argv)

    manifest = load_manifest()
    by_id = {m["id"]: m for m in manifest["models"]}

    if args.list:
        for m in manifest["models"]:
            ok, _ = _check_entry(m)
            state = "PRESENT" if ok else "missing"
            print(f"{m['id']:<18} [{m['group']:<6}] [{state:<7}] {m['role']}")
        return 0

    selected_ids = args.only if args.only else manifest["profiles"][args.profile]
    unknown = [mid for mid in selected_ids if mid not in by_id]
    if unknown:
        print(f"Unknown model id(s): {', '.join(unknown)}", file=sys.stderr)
        return 2

    if args.verify:
        all_ok = True
        for mid in selected_ids:
            ok, missing = _check_entry(by_id[mid])
            print(f"{mid:<18} {'OK' if ok else 'MISSING: ' + ', '.join(missing)}")
            if not ok:
                all_ok = False
        return 0 if all_ok else 1

    for mid in selected_ids:
        entry = by_id[mid]
        ok, missing = _check_entry(entry)
        if ok:
            print(f"[SKIP] {mid}: already present")
            continue
        src = entry["source"]
        if args.dry_run:
            print(f"[DRY-RUN] {mid} ({src}) -> missing: {', '.join(missing)}")
            continue
        print(f"[FETCH] {mid} ({src}) ...")
        if src == "ollama":
            subprocess.run(
                ["ollama", "pull", entry["model"]], check=True, timeout=1800,
                env={**os.environ, "OLLAMA_HOST": "127.0.0.1:11434"},
            )
        elif src == "huggingface_snapshot":
            _download_hf_snapshot(entry["repo_id"], REPO_ROOT / entry["local_dir"])
        elif src == "huggingface":
            for f in entry["files"]:
                target = REPO_ROOT / f["local"]
                if _verified(target, f):
                    continue
                _download_hf_file(entry["repo_id"], f["remote"], target)
        elif src == "http":
            for f in entry["files"]:
                target = REPO_ROOT / f["local"]
                if _verified(target, f):
                    continue
                if target.exists() and target.stat().st_size:
                    raise ValueError(f"Existing file failed verification: {target}")
                _download_http(f, target)
        verified, missing = _check_entry(entry)
        if not verified:
            raise RuntimeError(f"Installation incomplete: {missing}")
        print(f"[OK] {mid}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

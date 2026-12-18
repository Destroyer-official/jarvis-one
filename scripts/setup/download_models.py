"""Download and verify JARVIS ONE's local specialist models from configs/model_manifest.json.

Usage examples:
    python scripts/setup/download_models.py --list
    python scripts/setup/download_models.py --profile standard --dry-run
    python scripts/setup/download_models.py --profile minimal
    python scripts/setup/download_models.py --profile full --verify
"""

from __future__ import annotations

import argparse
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


def _download_http(url: str, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "jarvis-one-setup/1.0"})
    with urllib.request.urlopen(req, timeout=120) as resp, tmp.open("wb") as out:
        shutil.copyfileobj(resp, out, length=1024 * 1024)
    tmp.replace(target)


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
    if source == "huggingface_snapshot":
        target_dir = REPO_ROOT / entry["local_dir"]
        if not target_dir.is_dir() or not any(target_dir.iterdir()):
            missing.append(entry["local_dir"])
    else:
        for f in entry.get("files") or []:
            p = REPO_ROOT / f["local"]
            if not p.is_file() or p.stat().st_size == 0:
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
        if src == "huggingface_snapshot":
            _download_hf_snapshot(entry["repo_id"], REPO_ROOT / entry["local_dir"])
        elif src == "huggingface":
            for f in entry["files"]:
                target = REPO_ROOT / f["local"]
                if target.is_file() and target.stat().st_size > 0:
                    continue
                _download_hf_file(entry["repo_id"], f["remote"], target)
        elif src == "http":
            for f in entry["files"]:
                target = REPO_ROOT / f["local"]
                if target.is_file() and target.stat().st_size > 0:
                    continue
                _download_http(f["url"], target)
        print(f"[OK] {mid}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

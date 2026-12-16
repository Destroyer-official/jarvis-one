"""Isolated PaddleOCR-VL worker — runs ONLY inside the paddle subprocess.

Executed by ``plugin.py`` as::

    <venv python> -S worker.py --image <img> --out-dir <dir> \
        --envelope <envelope.json> --pipeline-version v1 --device cpu

with ``PYTHONPATH`` pointing at the isolated ``artifacts/paddle-env`` target
and ``PADDLE_PDX_CACHE_HOME`` at the isolated model cache. The ``-S`` flag
keeps the main venv's site-packages (notably torch, whose DLLs clash with the
paddle target) out of this process; ``paddleocr``/``paddlex`` are imported
lazily here so the main JARVIS process never imports them.

Always writes a JSON envelope (even on failure) so the parent plugin can
report honest errors without parsing paddle's log-heavy stdout.
"""

from __future__ import annotations

import argparse
import json
import time
import traceback
from pathlib import Path
from typing import Any


def _sanitize(value: Any) -> Any:
    """Convert paddle/numpy-flavoured values into plain JSON types."""
    if hasattr(value, "tolist"):
        return value.tolist()
    if isinstance(value, dict):
        return {str(k): _sanitize(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _find_blocks(payload: Any) -> list[dict[str, Any]]:
    """Recursively locate the first ``parsing_res_list`` in a saved result."""
    if isinstance(payload, dict):
        blocks = payload.get("parsing_res_list")
        if isinstance(blocks, list):
            return blocks
        for item in payload.values():
            found = _find_blocks(item)
            if found:
                return found
    elif isinstance(payload, list):
        for item in payload:
            found = _find_blocks(item)
            if found:
                return found
    return []


def _run(args: argparse.Namespace) -> dict[str, Any]:
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    start = time.time()

    from paddleocr import PaddleOCRVL  # noqa: PLC0415 - isolated env only

    pipeline = PaddleOCRVL(pipeline_version=args.pipeline_version, device=args.device)
    predict_start = time.time()
    results = list(pipeline.predict(args.image))
    predict_seconds = round(time.time() - predict_start, 3)

    files: list[str] = []
    markdown_parts: list[str] = []
    blocks: list[dict[str, Any]] = []
    for res in results:
        res.save_to_markdown(save_path=str(out_dir))
        res.save_to_json(save_path=str(out_dir))

    for md_path in sorted(out_dir.rglob("*.md")):
        markdown_parts.append(md_path.read_text(encoding="utf-8", errors="replace"))
        files.append(md_path.name)
    for json_path in sorted(out_dir.rglob("*.json")):
        files.append(json_path.name)
        try:
            payload = json.loads(json_path.read_text(encoding="utf-8", errors="replace"))
        except Exception:  # noqa: BLE001 - markdown is still usable on its own
            continue
        if not blocks:
            blocks = _find_blocks(payload)

    return {
        "available": True,
        "error": None,
        "markdown": "\n".join(markdown_parts).strip(),
        "blocks": _sanitize(blocks),
        "n_results": len(results),
        "predict_seconds": predict_seconds,
        "total_seconds": round(time.time() - start, 3),
        "pipeline_version": args.pipeline_version,
        "device": args.device,
        "files": files,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="PaddleOCR-VL isolated worker")
    parser.add_argument("--image", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--envelope", required=True)
    parser.add_argument("--pipeline-version", default="v1")
    parser.add_argument("--device", default="cpu")
    args = parser.parse_args()

    envelope_path = Path(args.envelope)
    try:
        envelope = _run(args)
        code = 0
    except Exception as exc:  # noqa: BLE001 - reported honestly to the parent
        envelope = {
            "available": False,
            "error": f"{type(exc).__name__}: {exc}",
            "traceback_tail": traceback.format_exc()[-4000:],
            "markdown": "",
            "blocks": [],
        }
        code = 2
    envelope_path.parent.mkdir(parents=True, exist_ok=True)
    envelope_path.write_text(
        json.dumps(_sanitize(envelope), ensure_ascii=False, indent=1), encoding="utf-8"
    )
    return code


if __name__ == "__main__":
    raise SystemExit(main())

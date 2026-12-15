"""
Plain-prompt probe for a local GGUF model through the REAL GGUFChatBackend.

Companion to run_eval.py: the gguf suite there exercises only the
json_schema/grammar path. This probe exercises the *plain* (no-grammar)
chat path with temp 0.6 / max_tokens 256 on three fixed prompts (the same
strings as the Qwen3 audit A/B, artifacts/qwen3-1.7b-audit.md section 4.1):

  factual     one short sentence naming Australia's capital
  bullets     exactly three bullet points (red, green, blue), nothing else
  extraction  only JSON {name, age:int, job, city} for a fixed sentence

A case is "clean" iff (deterministic, no LLM judge):
  factual     contains "Canberra", no <think> leak, no sentence repeated
              >=3 times, and <= 300 chars;
  bullets     the non-empty stripped lines are exactly 3 bullet lines
              mentioning red/green/blue in that order and nothing else;
  extraction  the whole content parses as JSON exactly equal to
              {"name": "Maria Chen", "age": 34,
               "job": "data engineer", "city": "Berlin"} (age an int).

One model per process invocation (clean llama.cpp load/teardown):

    $env:PYTHONPATH='src'
    artifacts\\venv\\Scripts\\python.exe scripts\\eval\\run_plain_prompts.py \
        --gguf-path models/jarvis/research/qwen3-1.7b-q4_k_m.gguf \
        --label qwen3 --report artifacts/qwen3-swap-plain-qwen3.json

Single-sample per prompt (temperature 0.6 is stochastic): treat a clean/
dirty verdict as one observation, not a rate. Exit 0 iff all 3 are clean.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

PROMPTS = [
    (
        "factual",
        "What is the capital of Australia? Answer in one short sentence.",
    ),
    (
        "bullets",
        "Reply with exactly three bullet points listing the colors red, "
        "green, and blue in that order. Do not add any other text.",
    ),
    (
        "extraction",
        "Extract the information from this sentence: 'Maria Chen, aged 34, "
        "works as a data engineer in Berlin.' Return only JSON with keys "
        '"name", "age", "job", "city". Age must be a number.',
    ),
]

EXPECTED_EXTRACTION = {
    "name": "Maria Chen",
    "age": 34,
    "job": "data engineer",
    "city": "Berlin",
}


def _sentences(content: str) -> list[str]:
    return [s.strip().lower() for s in re.split(r"(?<=[.!?])\s+", content.strip()) if s.strip()]


def check_factual(content: str) -> dict:
    counts = Counter(_sentences(content))
    most_repeated = max(counts.values(), default=0)
    signals = {
        "contains_canberra": "canberra" in content.lower(),
        "think_leak": "<think" in content.lower(),
        "max_sentence_repeats": most_repeated,
        "chars": len(content),
    }
    clean = (
        signals["contains_canberra"]
        and not signals["think_leak"]
        and most_repeated < 3
        and signals["chars"] <= 300
    )
    return {"clean": clean, "signals": signals}


def check_bullets(content: str) -> dict:
    lines = [ln.strip() for ln in content.strip().splitlines() if ln.strip()]
    bullet_lines = [ln for ln in lines if ln[:2] in ("- ", "* ") or ln.startswith("• ")]
    lowered = [ln.lower() for ln in bullet_lines]
    order_ok = (
        len(bullet_lines) == 3
        and "red" in lowered[0]
        and "green" in lowered[1]
        and "blue" in lowered[2]
    )
    signals = {
        "nonempty_lines": len(lines),
        "bullet_lines": len(bullet_lines),
        "order_red_green_blue": order_ok,
        "think_leak": "<think" in content.lower(),
    }
    clean = order_ok and len(lines) == 3 and not signals["think_leak"]
    return {"clean": clean, "signals": signals}


def check_extraction(content: str) -> dict:
    parsed = None
    parse_error = None
    try:
        parsed = json.loads(content)
    except Exception as exc:  # noqa: BLE001
        parse_error = str(exc)
    exact = parsed == EXPECTED_EXTRACTION and isinstance(parsed, dict) and isinstance(
        parsed.get("age"), int
    )
    return {
        "clean": bool(exact),
        "signals": {
            "parsed": parsed,
            "parse_error": parse_error,
            "think_leak": "<think" in content.lower(),
        },
    }


CHECKS = {"factual": check_factual, "bullets": check_bullets, "extraction": check_extraction}


async def run(gguf_path: str) -> dict:
    from jarvis_one.platform.chat_backends import GGUFChatBackend

    model_file = Path(gguf_path)
    if not model_file.is_absolute():
        model_file = ROOT / model_file
    backend = GGUFChatBackend(
        name="gguf-plain-probe",
        model=model_file.name,
        path=str(model_file),
        n_ctx=4096,
    )
    status = await backend.status()
    if not status.get("available"):
        raise SystemExit(f"GGUF backend unavailable: {status.get('reason')}")
    results = []
    for case_id, prompt in PROMPTS:
        started = time.perf_counter()
        generated = await backend.generate(
            prompt, temperature=0.6, max_tokens=256
        )
        content = str(generated.get("content") or "")
        scored = CHECKS[case_id](content)
        results.append(
            {
                "id": case_id,
                "prompt": prompt,
                "clean": scored["clean"],
                "signals": scored["signals"],
                "content": content,
                "elapsed_seconds": round(time.perf_counter() - started, 3),
            }
        )
        print(f"[{'CLEAN' if scored['clean'] else 'DIRTY'}] {case_id} "
              f"({results[-1]['elapsed_seconds']}s)")
        print(f"       content: {content!r}")
    backend._llama = None  # noqa: SLF001 - deliberate teardown of our own backend
    return {
        "gguf_model": str(model_file),
        "temperature": 0.6,
        "max_tokens": 256,
        "n_ctx": 4096,
        "results": results,
        "clean_count": sum(1 for r in results if r["clean"]),
        "total": len(results),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Plain-prompt probe for a GGUF model.")
    parser.add_argument("--gguf-path", required=True, help="Explicit .gguf model path.")
    parser.add_argument("--label", default="model", help="Short label for console output.")
    parser.add_argument("--report", required=True, help="Report JSON path to write.")
    args = parser.parse_args(argv)

    report = asyncio.run(run(args.gguf_path))
    report["label"] = args.label
    out = Path(args.report)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"{args.label}: {report['clean_count']}/{report['total']} clean")
    print(f"Report written: {out}")
    return 0 if report["clean_count"] == report["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

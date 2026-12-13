"""
Coverage measurement for the modern layers.

The repository still contains the pre-unification modules (core/agents/skills/
ui/tools) whose tests are intentionally thin; the release target applies to the
platform layers used by the product: `platform`, `plugins` and `gateway`. This
script measures branch coverage over the whole `jarvis_one` package, prints a
grouped summary, and fails only when the modern layers fall below the floor.

Run:
    artifacts\\venv\\Scripts\\python.exe scripts\\dev\\coverage_report.py
    artifacts\\venv\\Scripts\\python.exe scripts\\dev\\coverage_report.py --no-run
    artifacts\\venv\\Scripts\\python.exe scripts\\dev\\coverage_report.py --min-core 60
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
JSON_PATH = ROOT / "artifacts" / "coverage.json"
MODERN_LAYERS = ("platform", "plugins", "gateway")


def run_coverage() -> int:
    env = {**os.environ, "PYTHONPATH": "src"}
    erase = subprocess.run(
        [sys.executable, "-m", "coverage", "erase"],
        cwd=ROOT,
        env=env,
    )
    if erase.returncode != 0:
        return erase.returncode
    run = subprocess.run(
        [sys.executable, "-m", "coverage", "run", "-m", "pytest", "-q"],
        cwd=ROOT,
        env=env,
    )
    if run.returncode != 0:
        return run.returncode
    return subprocess.run(
        [sys.executable, "-m", "coverage", "json", "-o", str(JSON_PATH), "-q"],
        cwd=ROOT,
        env=env,
    ).returncode


def group_stats(payload: dict) -> dict[str, tuple[int, int]]:
    groups: dict[str, list[int]] = {}
    for path, info in payload["files"].items():
        parts = path.replace("\\", "/").split("/")
        name = parts[2] if len(parts) > 2 else parts[-1]
        summary = info["summary"]
        total = summary["num_statements"] + summary["num_branches"]
        covered = summary["covered_lines"] + summary["covered_branches"]
        bucket = groups.setdefault(name, [0, 0])
        bucket[0] += total
        bucket[1] += covered
    return {name: (total, covered) for name, (total, covered) in groups.items()}


def percent(covered: int, total: int) -> float:
    return 100.0 if total == 0 else covered / total * 100.0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-run", action="store_true", help="reuse artifacts/coverage.json")
    parser.add_argument(
        "--min-core",
        type=float,
        default=55.0,
        help="minimum branch coverage for platform+plugins+gateway (default 55)",
    )
    args = parser.parse_args(argv)

    if not args.no_run:
        code = run_coverage()
        if code != 0:
            print(f"coverage run failed (exit {code})")
            return code
    if not JSON_PATH.exists():
        print(f"missing {JSON_PATH}; run without --no-run first")
        return 2

    payload = json.loads(JSON_PATH.read_text(encoding="utf-8"))
    stats = group_stats(payload)

    print(f"{'group':14s} {'covered':>9s} {'total':>7s} {'cover':>7s}")
    print("-" * 42)
    ordered = sorted(
        stats.items(),
        key=lambda item: percent(item[1][1], item[1][0]),
        reverse=True,
    )
    for name, (total, covered) in ordered:
        print(f"{name:14s} {covered:9d} {total:7d} {percent(covered, total):6.1f}%")

    overall = payload["totals"]["percent_covered"]
    print("-" * 42)
    print(f"{'overall':14s} {'':>9s} {'':>7s} {overall:6.1f}%")

    total = sum(stats.get(name, (0, 0))[0] for name in MODERN_LAYERS)
    covered = sum(stats.get(name, (0, 0))[1] for name in MODERN_LAYERS)
    modern = percent(covered, total)
    print(f"{'modern layers':14s} {covered:9d} {total:7d} {modern:6.1f}%  "
          f"(floor {args.min_core:.0f}%)")

    if modern + 1e-9 < args.min_core:
        print(f"FAIL: modern-layer coverage {modern:.1f}% is below {args.min_core:.1f}%")
        return 1
    print("PASS: modern-layer coverage floor met")
    print("NOTE: the overall number includes legacy modules with thin coverage;")
    print("      it is reported for honesty, not used as the release gate.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

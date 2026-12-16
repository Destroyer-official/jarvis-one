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

Chunked run (--chunked):
    The single full-suite coverage subprocess can die natively (Windows
    0xC0000005 / exit -1073741819 inside torch/safetensors while the embedder
    loads under coverage tracing, notably when test_memory_api* constructs
    MemoryAPI repeatedly), and a long monolithic run is easily lost when the
    harness restarts. --chunked therefore runs coverage per test-file group in
    its own subprocess -- unit chunks a-g / h-o / p-z plus integration -- each
    with COVERAGE_FILE pointed at its own parallel-mode data file under
    artifacts\\coverage_chunks\\, then combines the chunk data files with
    `coverage combine` and emits the same artifacts\\coverage.json + grouped
    summary + floor gate as the default mode. A chunk that dies with a native
    crash is retried once; if it crashes again it is recorded as crashed, its
    (partial) data is excluded, and the remaining chunks still produce a
    report -- always with an explicit INCOMPLETE COVERAGE caveat, never a
    silent claim of full-suite coverage. Chunk outcomes are recorded in
    artifacts\\coverage-chunks.json (updated after every chunk).

    artifacts\\venv\\Scripts\\python.exe scripts\\dev\\coverage_report.py --chunked
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[2]
JSON_PATH = ROOT / "artifacts" / "coverage.json"
MODERN_LAYERS = ("platform", "plugins", "gateway")

CHUNK_DIR = ROOT / "artifacts" / "coverage_chunks"
CHUNK_MANIFEST = ROOT / "artifacts" / "coverage-chunks.json"
COMBINED_DATA_FILE = ROOT / ".coverage"

# Windows STATUS_ACCESS_VIOLATION (0xC0000005), as a signed subprocess exit
# code on Windows and as its unsigned equivalent elsewhere.
NATIVE_CRASH_CODES = frozenset({-1073741819, 3221225477})
MAX_CHUNK_ATTEMPTS = 2


def is_native_crash(returncode: int | None) -> bool:
    return returncode in NATIVE_CRASH_CODES


class Chunk(NamedTuple):
    name: str
    files: tuple[str, ...]


# Plain classes (not dataclasses): tests/unit/test_coverage_report.py loads
# this script via importlib without registering it in sys.modules, which
# breaks dataclass processing on Python 3.12.
class ChunkResult:
    def __init__(
        self,
        name: str,
        files: tuple[str, ...] = (),
        status: str = "pending",  # completed | failed | crashed
        attempts: int = 0,
        returncode: int | None = None,
        data_files: tuple[str, ...] = (),
        detail: str = "",
    ) -> None:
        self.name = name
        self.files = tuple(files)
        self.status = status
        self.attempts = attempts
        self.returncode = returncode
        self.data_files = tuple(data_files)
        self.detail = detail

    @property
    def included_in_coverage(self) -> bool:
        return self.status != "crashed" and bool(self.data_files)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "files": list(self.files),
            "status": self.status,
            "attempts": self.attempts,
            "returncode": self.returncode,
            "data_files": list(self.data_files),
            "detail": self.detail,
        }


def _initial_letter(filename: str) -> str:
    stem = Path(filename).stem
    if stem.startswith("test_"):
        stem = stem[len("test_"):]
    return stem[:1].lower()


def build_chunks(root: Path = ROOT) -> list[Chunk]:
    """Group every test file under tests/ into coverage chunks.

    Unit files are split by the initial letter after ``test_`` into a-g,
    h-o and p-z chunks; everything under tests/integration/ forms the
    integration chunk. Any other test file (other directories, nested unit
    files, non-letter initials) lands in an explicit catch-all chunk so no
    test file is ever silently left out of a chunked run.
    """
    tests_dir = root / "tests"
    groups: dict[str, list[str]] = {}
    if tests_dir.is_dir():
        candidates = sorted(
            p
            for p in tests_dir.rglob("*.py")
            if p.name.startswith("test_") or p.name.endswith("_test.py")
        )
        for path in candidates:
            rel = path.relative_to(tests_dir)
            posix = path.relative_to(root).as_posix()
            if len(rel.parts) == 2 and rel.parts[0] == "unit":
                letter = _initial_letter(path.name)
                if "a" <= letter <= "g":
                    name = "unit-a-g"
                elif "h" <= letter <= "o":
                    name = "unit-h-o"
                elif "p" <= letter <= "z":
                    name = "unit-p-z"
                else:
                    name = "unit-other"
            elif len(rel.parts) == 2 and rel.parts[0] == "integration":
                name = "integration"
            else:
                name = "other"
            groups.setdefault(name, []).append(posix)
    order = ("unit-a-g", "unit-h-o", "unit-p-z", "unit-other", "integration", "other")
    return [
        Chunk(name=name, files=tuple(groups[name]))
        for name in order
        if groups.get(name)
    ]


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


def _chunk_data_paths(chunk_name: str, chunk_dir: Path = CHUNK_DIR) -> list[Path]:
    return sorted(chunk_dir.glob(f".coverage.{chunk_name}.*"))


def _clean_chunk_data(chunk_name: str, chunk_dir: Path = CHUNK_DIR) -> None:
    for path in _chunk_data_paths(chunk_name, chunk_dir):
        path.unlink(missing_ok=True)
    (chunk_dir / f".coverage.{chunk_name}").unlink(missing_ok=True)


def _relative(path: Path) -> str:
    try:
        return path.relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def _excluded_chunks(results: list[ChunkResult]) -> list[str]:
    return [r.name for r in results if not r.included_in_coverage]


def _write_manifest(results: list[ChunkResult], expected: list[str]) -> None:
    CHUNK_MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    excluded = _excluded_chunks(results)
    finished = [r.name for r in results]
    payload = {
        "chunks": [r.to_dict() for r in results],
        "expected_chunks": expected,
        "complete": bool(expected) and finished == expected and not excluded,
        "excluded_chunks": excluded,
    }
    CHUNK_MANIFEST.write_text(
        json.dumps(payload, indent=2) + "\n", encoding="utf-8"
    )


def _load_chunk_manifest() -> list[ChunkResult] | None:
    if not CHUNK_MANIFEST.exists():
        return None
    try:
        payload = json.loads(CHUNK_MANIFEST.read_text(encoding="utf-8"))
        return [
            ChunkResult(
                name=str(entry["name"]),
                files=tuple(entry.get("files", ())),
                status=str(entry.get("status", "pending")),
                attempts=int(entry.get("attempts", 0)),
                returncode=entry.get("returncode"),
                data_files=tuple(entry.get("data_files", ())),
                detail=str(entry.get("detail", "")),
            )
            for entry in payload["chunks"]
        ]
    except (KeyError, TypeError, ValueError):
        return None


def _run_chunk_once(chunk: Chunk, env: dict[str, str]) -> int:
    chunk_env = {
        **env,
        "COVERAGE_FILE": str(CHUNK_DIR / f".coverage.{chunk.name}"),
    }
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "coverage",
            "run",
            "--parallel-mode",
            "-m",
            "pytest",
            "-q",
            *chunk.files,
        ],
        cwd=ROOT,
        env=chunk_env,
    ).returncode


def run_coverage_chunked() -> tuple[list[ChunkResult], int]:
    """Run coverage chunk by chunk, combine, and emit coverage.json.

    Returns (results, code) where code is 0 only when combining the chunk
    data and writing the JSON both succeeded; chunk-level failures are
    reported through the results and handled by the caller.
    """
    chunks = build_chunks()
    if not chunks:
        print("no test files found under tests/; nothing to run")
        return [], 1

    CHUNK_DIR.mkdir(parents=True, exist_ok=True)
    for stale in CHUNK_DIR.glob(".coverage*"):
        stale.unlink(missing_ok=True)
    for stale in ROOT.glob(".coverage*"):
        if stale.is_file():
            stale.unlink(missing_ok=True)

    env = {**os.environ, "PYTHONPATH": "src"}
    expected = [chunk.name for chunk in chunks]
    results: list[ChunkResult] = []

    for chunk in chunks:
        result = ChunkResult(name=chunk.name, files=chunk.files)
        print(
            f"[chunk {chunk.name}] {len(chunk.files)} test files: "
            + ", ".join(chunk.files),
            flush=True,
        )
        for attempt in range(1, MAX_CHUNK_ATTEMPTS + 1):
            _clean_chunk_data(chunk.name)
            code = _run_chunk_once(chunk, env)
            result.attempts = attempt
            result.returncode = code
            if code == 0:
                result.status = "completed"
                break
            if is_native_crash(code) and attempt < MAX_CHUNK_ATTEMPTS:
                print(
                    f"[chunk {chunk.name}] native crash (exit {code}); "
                    f"retrying once (attempt {attempt + 1}/{MAX_CHUNK_ATTEMPTS})",
                    flush=True,
                )
                continue
            if is_native_crash(code):
                result.status = "crashed"
                result.detail = (
                    f"native crash exit {code} after {attempt} attempt(s)"
                )
            else:
                result.status = "failed"
                result.detail = f"pytest exited {code}"
            break

        data_paths = _chunk_data_paths(chunk.name)
        if result.status == "crashed":
            # Exclude partial data from the crashed process: the report is
            # over the completed chunks only, and says so explicitly.
            for path in data_paths:
                path.unlink(missing_ok=True)
            data_paths = []
        result.data_files = tuple(_relative(p) for p in data_paths)
        if result.status == "completed" and not data_paths:
            result.status = "failed"
            result.detail = "pytest exited 0 but produced no coverage data"
        elif result.status == "failed" and not data_paths:
            result.detail += "; no coverage data produced"

        results.append(result)
        _write_manifest(results, expected)
        print(
            f"[chunk {chunk.name}] {result.status} "
            f"attempts={result.attempts} exit={result.returncode} "
            f"data_files={len(data_paths)}",
            flush=True,
        )

    data_files = [
        Path(entry) if Path(entry).is_absolute() else ROOT / entry
        for result in results
        for entry in result.data_files
        if (Path(entry) if Path(entry).is_absolute() else ROOT / entry).is_file()
    ]
    if not data_files:
        print("no chunk produced coverage data; cannot combine")
        _write_manifest(results, expected)
        return results, 1

    combine = subprocess.run(
        [
            sys.executable,
            "-m",
            "coverage",
            "combine",
            f"--data-file={COMBINED_DATA_FILE}",
            *[str(p) for p in data_files],
        ],
        cwd=ROOT,
        env=env,
    )
    if combine.returncode != 0:
        print(f"coverage combine failed (exit {combine.returncode})")
        _write_manifest(results, expected)
        return results, combine.returncode

    json_code = subprocess.run(
        [sys.executable, "-m", "coverage", "json", "-o", str(JSON_PATH), "-q"],
        cwd=ROOT,
        env=env,
    ).returncode
    _write_manifest(results, expected)
    return results, json_code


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


def _print_chunk_summary(results: list[ChunkResult]) -> None:
    completed = sum(r.status == "completed" for r in results)
    failed = sum(r.status == "failed" for r in results)
    crashed = sum(r.status == "crashed" for r in results)
    print(
        f"chunks: {completed} completed, {failed} failed, {crashed} crashed "
        f"(of {len(results)})"
    )
    for result in results:
        if result.status != "completed":
            print(
                f"  ! chunk {result.name}: {result.status} "
                f"exit={result.returncode} attempts={result.attempts} "
                f"files={len(result.files)} {result.detail}".rstrip()
            )
    excluded = _excluded_chunks(results)
    if excluded:
        print(
            "INCOMPLETE COVERAGE: chunk(s) "
            + ", ".join(excluded)
            + " produced no usable data and are excluded; the percentages "
            "below cover the completed chunks only and understate "
            "full-suite coverage."
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-run", action="store_true", help="reuse artifacts/coverage.json")
    parser.add_argument(
        "--chunked",
        action="store_true",
        help=(
            "run coverage per test-file group (unit a-g/h-o/p-z + integration) "
            "in separate subprocesses, combine the data files, then report; "
            "a natively crashing chunk is retried once, then recorded and "
            "excluded with an explicit incomplete-coverage caveat"
        ),
    )
    parser.add_argument(
        "--min-core",
        type=float,
        default=55.0,
        help="minimum branch coverage for platform+plugins+gateway (default 55)",
    )
    args = parser.parse_args(argv)

    chunk_results: list[ChunkResult] | None = None
    if not args.no_run:
        if args.chunked:
            chunk_results, code = run_coverage_chunked()
            _print_chunk_summary(chunk_results)
            if code != 0:
                print(f"chunked coverage combine/report failed (exit {code})")
                return code
            if not any(r.data_files for r in chunk_results):
                print("FAIL: no chunk produced coverage data; no report emitted")
                return 1
        else:
            code = run_coverage()
            if code != 0:
                print(f"coverage run failed (exit {code})")
                return code
    elif args.chunked:
        chunk_results = _load_chunk_manifest()
        if chunk_results is None:
            print(
                "WARNING: --chunked --no-run but no chunk manifest "
                f"({CHUNK_MANIFEST}) found; chunk status unknown for this "
                "pre-existing coverage.json"
            )
        else:
            _print_chunk_summary(chunk_results)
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

    failed = modern + 1e-9 < args.min_core
    incomplete = (
        chunk_results is not None and bool(_excluded_chunks(chunk_results))
    )
    chunk_failed = (
        chunk_results is not None
        and any(r.status != "completed" for r in chunk_results)
    )
    if failed:
        print(f"FAIL: modern-layer coverage {modern:.1f}% is below {args.min_core:.1f}%")
    if incomplete:
        print(
            "FAIL: chunked coverage is incomplete (see INCOMPLETE COVERAGE "
            "above); the floor verdict applies to the completed chunks only, "
            "not the full suite"
        )
    elif chunk_failed:
        print("FAIL: one or more chunks failed; see chunk summary above")
    if failed or incomplete or chunk_failed:
        return 1
    print("PASS: modern-layer coverage floor met")
    print("NOTE: the overall number includes legacy modules with thin coverage;")
    print("      it is reported for honesty, not used as the release gate.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

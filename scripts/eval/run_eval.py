"""
Offline evaluation harness for JARVIS ONE (deterministic-first, no LLM judge).

Runs three golden suites against the REAL backends/APIs:

  gguf            Tool-call / schema-validity cases fed to the local GGUF
                  backend (`GGUFChatBackend.generate(json_schema=...)`, which
                  builds a llama.cpp grammar from the case schema). A case
                  passes iff the reply is parseable JSON, validates against
                  the schema subset implemented here (type / required /
                  properties / items / enum), and matches any
                  `expect_equals` / `expect_paths` values.
  memory          Recall cases against a real `MemoryAPI` rooted in a fresh
                  temporary directory (never the live data dir). Facts are
                  stored with `remember(...)`, then `recall(...)` must return
                  hits containing every `expect_contains` string and none of
                  the `expect_absent` strings.
  backend_status  Honesty cases against real `OllamaChatBackend.status()`
                  (which probes the real Ollama `/api/tags`):
                    * a dead host (127.0.0.1:9) must report
                      `available: false` with a non-empty reason;
                    * a live host (`match_tags: true`) is cross-checked
                      against an independent raw `GET /api/tags` performed by
                      this harness: the backend must report available iff
                      the raw tags payload actually lists the model, with a
                      reason naming the model / "not pulled" when absent.
                      When the model really is pulled this asserts the
                      classic "live Ollama reports model present" behaviour;
                      when it is not, it asserts the backend says so honestly
                      instead of faking availability.

Usage (from the repo root, PowerShell):
    $env:PYTHONPATH='src'
    artifacts\\venv\\Scripts\\python.exe scripts\\eval\\run_eval.py
    artifacts\\venv\\Scripts\\python.exe scripts\\eval\\run_eval.py --suite gguf --suite memory
    artifacts\\venv\\Scripts\\python.exe scripts\\eval\\run_eval.py --report artifacts\\eval-report.json

Exit code is 0 iff every selected case passed, 1 otherwise. The full report
(per-case evidence included) is written as JSON to the --report path
(default: artifacts/eval-report.json). Runtime is dominated by the one-time
GGUF load plus a few short generations and the one-time MemoryAPI embedder
load; expect well under 5 minutes on this machine.

Environment overrides:
    JARVIS_EVAL_GGUF_MODEL   Path to the .gguf file (else the first
                             models/jarvis/research/*.gguf, preferring the
                             configured gguf-local default, qwen3-1.7b).
"""

from __future__ import annotations

import argparse
import asyncio
import gc
import json
import os
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

EVAL_DIR = Path(__file__).resolve().parent
DEFAULT_GOLDEN_DIR = EVAL_DIR / "golden"
DEFAULT_REPORT = ROOT / "artifacts" / "eval-report.json"
DEFAULT_OLLAMA_HOST = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_MODEL = "qwen2.5:3b"
PREFERRED_GGUF = "qwen3-1.7b-q4_k_m.gguf"

SUITES = ("gguf", "memory", "backend_status")
# Default run order: lighter suites first, the GGUF generation suite last.
# Each heavy suite also drops its backend/API and gc.collect()s on exit so
# the 1.1GB llama.cpp context and the torch/chroma memory tiers are never
# held resident at the same time.
DEFAULT_SUITE_ORDER = ("memory", "backend_status", "gguf")
CASE_FILES = {
    "gguf": "gguf_tool_schema.jsonl",
    "memory": "memory_recall.jsonl",
    "backend_status": "backend_status.jsonl",
}


# ── loaders ────────────────────────────────────────────────────────────────

def load_jsonl(path: Path) -> list[dict[str, Any]]:
    """Load a .jsonl golden file (blank lines and `#` comments are skipped)."""
    cases: list[dict[str, Any]] = []
    for lineno, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        try:
            value = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{lineno}: invalid JSON: {exc}") from exc
        if not isinstance(value, dict):
            raise ValueError(f"{path}:{lineno}: golden case must be a JSON object")
        cases.append(value)
    return cases


def find_gguf_model(explicit: Optional[str] = None, repo_root: Path = ROOT) -> Optional[Path]:
    """Resolve the local GGUF file: explicit arg > env > preferred > any .gguf."""
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    env_path = os.environ.get("JARVIS_EVAL_GGUF_MODEL")
    if env_path:
        candidates.append(Path(env_path))
    research = repo_root / "models" / "jarvis" / "research"
    candidates.append(research / PREFERRED_GGUF)
    if research.is_dir():
        candidates.extend(sorted(research.glob("*.gguf")))
    for candidate in candidates:
        path = candidate if candidate.is_absolute() else repo_root / candidate
        if path.is_file() and path.suffix.lower() == ".gguf":
            return path
    return None


# ── deterministic scoring (pure functions, unit-tested with fake cases) ────

def _type_ok(value: Any, type_name: str) -> bool:
    if type_name == "object":
        return isinstance(value, dict)
    if type_name == "array":
        return isinstance(value, list)
    if type_name == "string":
        return isinstance(value, str)
    if type_name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if type_name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if type_name == "boolean":
        return isinstance(value, bool)
    return True  # unknown type keyword: do not failing on it (grammar is authoritative)


def validate_against_schema(value: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    """Validate `value` against the deterministic JSON-Schema subset we use.

    Supports: type, enum, required, properties, items. Returns error strings
    (empty == valid). Anything outside the subset is ignored on purpose: the
    llama.cpp grammar already constrained generation, this check is the
    independent, human-readable assertion.
    """
    errors: list[str] = []
    if not isinstance(schema, dict):
        return errors
    type_name = schema.get("type")
    if type_name is not None and not _type_ok(value, type_name):
        return [f"{path}: expected type {type_name}, got {type(value).__name__}"]
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} not in enum {schema['enum']!r}")
    if isinstance(value, dict):
        for key in schema.get("required") or []:
            if key not in value:
                errors.append(f"{path}: missing required key {key!r}")
        for key, subschema in (schema.get("properties") or {}).items():
            if key in value:
                errors.extend(validate_against_schema(value[key], subschema, f"{path}.{key}"))
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for index, item in enumerate(value):
            errors.extend(validate_against_schema(item, schema["items"], f"{path}[{index}]"))
    return errors


def _lookup_dotted(value: Any, dotted: str) -> Any:
    current = value
    for part in dotted.split("."):
        if not isinstance(current, dict) or part not in current:
            raise KeyError(part)
        current = current[part]
    return current


def score_json_content(content: str, case: dict[str, Any]) -> dict[str, Any]:
    """Score one GGUF reply: parseable JSON + schema + expected values."""
    try:
        parsed = json.loads(content)
    except Exception as exc:  # noqa: BLE001
        return {"passed": False, "detail": f"reply is not parseable JSON: {exc}", "parsed": None}
    errors: list[str] = []
    schema = case.get("schema")
    if isinstance(schema, dict):
        errors.extend(validate_against_schema(parsed, schema))
    for key, expected in (case.get("expect_equals") or {}).items():
        actual = parsed.get(key) if isinstance(parsed, dict) else None
        if actual != expected:
            errors.append(f"key {key!r}: expected {expected!r}, got {actual!r}")
    for dotted, expected in (case.get("expect_paths") or {}).items():
        try:
            actual = _lookup_dotted(parsed, dotted)
        except KeyError:
            errors.append(f"path {dotted!r}: missing")
            continue
        if actual != expected:
            errors.append(f"path {dotted!r}: expected {expected!r}, got {actual!r}")
    for needle in case.get("expect_contains") or []:
        if str(needle).lower() not in content.lower():
            errors.append(f"reply does not contain {needle!r}")
    if errors:
        return {"passed": False, "detail": "; ".join(errors), "parsed": parsed}
    return {"passed": True, "detail": "valid JSON matching schema and expectations", "parsed": parsed}


def score_memory_hits(contents: list[str], case: dict[str, Any]) -> tuple[bool, str]:
    """Pass iff every expect_contains appears and no expect_absent appears."""
    joined = "\n".join(contents).lower()
    missing = [n for n in (case.get("expect_contains") or []) if str(n).lower() not in joined]
    leaked = [n for n in (case.get("expect_absent") or []) if str(n).lower() in joined]
    problems: list[str] = []
    if missing:
        problems.append(f"missing expected content: {missing!r}")
    if leaked:
        problems.append(f"unexpected/absent-violating content present: {leaked!r}")
    if problems:
        return False, "; ".join(problems)
    return True, f"{len(contents)} hit(s) contain all expected content and no absent content"


def model_present_in_tags(payload: Any, model: str) -> bool:
    """Ground truth from a raw Ollama /api/tags payload."""
    models = (payload or {}).get("models") if isinstance(payload, dict) else None
    for entry in models or []:
        if not isinstance(entry, dict):
            continue
        for key in ("name", "model"):
            candidate = str(entry.get(key) or "")
            if candidate == model or candidate.startswith(model + ":"):
                return True
    return False


def score_status_case(
    status: dict[str, Any],
    raw_model_names: Optional[list[str]],
    case: dict[str, Any],
) -> tuple[bool, str]:
    """Score one backend-status case from (backend status, raw tags names).

    `raw_model_names is None` means the independent raw /api/tags fetch failed.
    """
    available = bool(status.get("available"))
    reason = str(status.get("reason") or "")
    model = str(case.get("model") or DEFAULT_OLLAMA_MODEL)
    if case.get("match_tags"):
        if raw_model_names is None:
            return False, "live Ollama /api/tags unreachable (is `ollama serve` running?)"
        present = any(n == model or n.startswith(model + ":") for n in raw_model_names)
        if available != present:
            return False, (
                f"backend reports available={available} but raw /api/tags "
                f"{'lists' if present else 'does not list'} model {model!r} (tags: {raw_model_names!r})"
            )
        if present:
            ok = "present" in reason.lower() or "reachable" in reason.lower()
            return ok, (
                "backend reports model present, matching raw /api/tags"
                if ok else f"model present in tags but reason does not say so: {reason!r}"
            )
        honest_reason = (
            model in reason or "not pulled" in reason.lower() or "no models" in reason.lower()
        )
        return honest_reason, (
            "backend honestly reports model not pulled, matching raw /api/tags"
            if honest_reason else f"model absent from tags but reason does not name it: {reason!r}"
        )
    problems: list[str] = []
    if "expect_available" in case and available != bool(case["expect_available"]):
        problems.append(f"expected available={case['expect_available']}, got {available}")
    if case.get("expect_reason_nonempty") and not reason.strip():
        problems.append("expected a non-empty status reason")
    for needle in case.get("expect_reason_contains_any") or []:
        if str(needle).lower() not in reason.lower():
            problems.append(f"reason {reason!r} contains none of {case['expect_reason_contains_any']!r}")
            break
    if problems:
        return False, "; ".join(problems)
    return True, f"available={available}, reason={reason!r}"


def summarise(results: list[dict[str, Any]]) -> dict[str, Any]:
    by_suite: dict[str, dict[str, Any]] = {}
    for result in results:
        bucket = by_suite.setdefault(result["suite"], {"total": 0, "passed": 0, "failed": 0})
        bucket["total"] += 1
        bucket["passed" if result["passed"] else "failed"] += 1
    passed = sum(1 for r in results if r["passed"])
    total = len(results)
    return {
        "total": total,
        "passed": passed,
        "failed": total - passed,
        "pass_rate": round(passed / total, 4) if total else 0.0,
        "by_suite": by_suite,
    }


def _result(
    case_id: str,
    suite: str,
    passed: bool,
    detail: str,
    evidence: Optional[dict[str, Any]] = None,
    elapsed: float = 0.0,
) -> dict[str, Any]:
    return {
        "id": case_id,
        "suite": suite,
        "passed": bool(passed),
        "detail": detail,
        "evidence": evidence or {},
        "elapsed_seconds": round(elapsed, 3),
    }


# ── suites (real backends/APIs) ────────────────────────────────────────────

async def run_gguf_suite(
    cases: list[dict[str, Any]],
    gguf_path: Optional[str] = None,
) -> list[dict[str, Any]]:
    from jarvis_one.platform.chat_backends import GGUFChatBackend

    model_file = find_gguf_model(gguf_path)
    results: list[dict[str, Any]] = []
    if model_file is None:
        for case in cases:
            results.append(_result(
                str(case.get("id", "?")), "gguf", False,
                "no local GGUF model found under models/jarvis/research/ "
                "(set JARVIS_EVAL_GGUF_MODEL or pass --gguf-path)",
            ))
        return results

    backend = GGUFChatBackend(
        name="gguf-eval",
        model=model_file.name,
        path=str(model_file),
        n_ctx=2048,
    )
    status = await backend.status()
    if not status.get("available"):
        for case in cases:
            results.append(_result(
                str(case.get("id", "?")), "gguf", False,
                f"GGUF backend unavailable: {status.get('reason')}",
                evidence={"status": status, "model_path": str(model_file)},
            ))
        return results

    for case in cases:
        started = time.perf_counter()
        case_id = str(case.get("id", "?"))
        try:
            generated = await backend.generate(
                str(case.get("prompt") or ""),
                system=case.get("system") or None,
                temperature=float(case.get("temperature", 0.0)),
                max_tokens=int(case.get("max_tokens", 128)),
                json_schema=case.get("schema") if isinstance(case.get("schema"), dict) else None,
            )
            content = str(generated.get("content") or "")
            scored = score_json_content(content, case)
            results.append(_result(
                case_id, "gguf", scored["passed"], scored["detail"],
                evidence={
                    "model": generated.get("model"),
                    "content": content,
                    "parsed": scored["parsed"],
                },
                elapsed=time.perf_counter() - started,
            ))
        except Exception as exc:  # noqa: BLE001 - per-case isolation, honest failure
            results.append(_result(
                case_id, "gguf", False, f"generation failed: {exc}",
                elapsed=time.perf_counter() - started,
            ))
    # Release the llama.cpp context before any later suite loads its models.
    backend._llama = None  # noqa: SLF001 - deliberate teardown of our own backend
    del backend
    gc.collect()
    return results


def run_memory_suite(
    cases: list[dict[str, Any]],
    base_dir: Optional[Path] = None,
) -> list[dict[str, Any]]:
    """One real MemoryAPI in a temp dir; each case uses its own session_id."""
    from jarvis_one.platform.memory_api import MemoryAPI

    results: list[dict[str, Any]] = []
    persist_dir = (
        Path(base_dir) if base_dir is not None
        else Path(tempfile.mkdtemp(prefix="jarvis-eval-memory-"))
    )
    try:
        api = MemoryAPI({"memory": {"persist_directory": str(persist_dir)}})
    except Exception as exc:  # noqa: BLE001 - honest per-case failures, no abort
        if base_dir is None:
            shutil.rmtree(persist_dir, ignore_errors=True)
        return [
            _result(str(c.get("id", "?")), "memory", False, f"MemoryAPI init failed: {exc}")
            for c in cases
        ]
    try:
        for case in cases:
            started = time.perf_counter()
            case_id = str(case.get("id", "?"))
            try:
                for turn in case.get("store") or []:
                    api.remember(
                        str(turn.get("session_id") or case.get("session_id") or "eval"),
                        str(turn.get("user_input") or ""),
                        str(turn.get("assistant_response") or ""),
                        facts=turn.get("facts") or None,
                    )
                hits = api.recall(
                    str(case.get("session_id") or "eval"),
                    str(case.get("recall_query") or ""),
                    top_k=int(case.get("top_k", 5)),
                    tier=str(case.get("tier") or "all"),
                )
                contents = [str(hit.content) for hit in hits]
                passed, detail = score_memory_hits(contents, case)
                results.append(_result(
                    case_id, "memory", passed, detail,
                    evidence={
                        "query": case.get("recall_query"),
                        "hits": [
                            {"tier": hit.tier, "content": str(hit.content)[:300]}
                            for hit in hits[:5]
                        ],
                    },
                    elapsed=time.perf_counter() - started,
                ))
            except Exception as exc:  # noqa: BLE001
                results.append(_result(
                    case_id, "memory", False, f"memory case error: {exc}",
                    elapsed=time.perf_counter() - started,
                ))
    finally:
        # Release torch/chroma/embedder state before any later suite loads GGUF.
        # Chroma may still hold mmap handles on Windows; never let temp-dir
        # cleanup failure discard real case results.
        api = locals().get("api")
        if api is not None:
            del api
        gc.collect()
        if base_dir is None:
            shutil.rmtree(persist_dir, ignore_errors=True)
    return results


async def _fetch_raw_tag_names(host: str, timeout: float = 5.0) -> tuple[Optional[list[str]], Optional[str]]:
    """Independent raw GET <host>/api/tags; returns (names, error)."""
    import httpx  # lazy: keep loaders/scoring importable without httpx

    url = host.rstrip("/") + "/api/tags"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.get(url)
        if response.status_code != 200:
            return None, f"GET {url} -> HTTP {response.status_code}"
        payload = response.json()
        names = [
            str(entry.get("name") or entry.get("model") or "")
            for entry in (payload.get("models") or []) if isinstance(entry, dict)
        ]
        return [n for n in names if n], None
    except Exception as exc:  # noqa: BLE001
        return None, f"GET {url} failed: {exc}"


async def run_backend_status_suite(
    cases: list[dict[str, Any]],
    ollama_host: str = DEFAULT_OLLAMA_HOST,
    ollama_model: str = DEFAULT_OLLAMA_MODEL,
) -> list[dict[str, Any]]:
    from jarvis_one.platform.chat_backends import OllamaChatBackend

    results: list[dict[str, Any]] = []
    for case in cases:
        started = time.perf_counter()
        case_id = str(case.get("id", "?"))
        host = str(case.get("host") or ollama_host)
        model = str(case.get("model") or ollama_model)
        try:
            backend = OllamaChatBackend(host=host, model=model, timeout=5.0)
            status = await backend.status()
            raw_names: Optional[list[str]] = None
            raw_error: Optional[str] = None
            if case.get("match_tags"):
                raw_names, raw_error = await _fetch_raw_tag_names(host)
            passed, detail = score_status_case(status, raw_names, case)
            if raw_error:
                detail = f"{detail} [raw tags: {raw_error}]"
            results.append(_result(
                case_id, "backend_status", passed, detail,
                evidence={
                    "status": status,
                    "raw_tag_models": raw_names,
                    "raw_tag_error": raw_error,
                },
                elapsed=time.perf_counter() - started,
            ))
        except Exception as exc:  # noqa: BLE001
            results.append(_result(
                case_id, "backend_status", False, f"status case error: {exc}",
                elapsed=time.perf_counter() - started,
            ))
    return results


# ── report / CLI ───────────────────────────────────────────────────────────

def write_report(report: dict[str, Any], path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    return path


def print_results(results: list[dict[str, Any]], summary: dict[str, Any]) -> None:
    for result in results:
        mark = "PASS" if result["passed"] else "FAIL"
        print(f"[{mark}] {result['suite']}/{result['id']} ({result['elapsed_seconds']}s) - {result['detail']}")
        if result["passed"] is False and result["suite"] == "gguf":
            content = (result.get("evidence") or {}).get("content")
            if content:
                print(f"       model content: {content!r}")
    print(
        f"SUMMARY: {summary['passed']}/{summary['total']} passed, "
        f"{summary['failed']} failed (pass_rate={summary['pass_rate']})"
    )
    for suite, bucket in sorted(summary["by_suite"].items()):
        print(f"  {suite}: {bucket['passed']}/{bucket['total']} passed")


def _load_cases(suite: str, golden_dir: Path) -> list[dict[str, Any]]:
    return load_jsonl(golden_dir / CASE_FILES[suite])


async def _run(suites: list[str], args: argparse.Namespace) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    golden_dir = Path(args.golden_dir)
    for suite in suites:
        cases = _load_cases(suite, golden_dir)
        if suite == "gguf":
            results.extend(await run_gguf_suite(cases, gguf_path=args.gguf_path))
        elif suite == "memory":
            results.extend(run_memory_suite(cases))
        elif suite == "backend_status":
            results.extend(await run_backend_status_suite(
                cases, ollama_host=args.ollama_host, ollama_model=args.ollama_model,
            ))
    return results


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="JARVIS ONE offline evaluation harness (deterministic-first).")
    parser.add_argument("--suite", action="append", default=[], choices=list(SUITES),
                        help="Suite to run (repeatable/comma-separated). Default: all suites.")
    parser.add_argument("--golden-dir", default=str(DEFAULT_GOLDEN_DIR), help="Directory of golden .jsonl cases.")
    parser.add_argument("--report", default=str(DEFAULT_REPORT), help="Report JSON path to write.")
    parser.add_argument("--gguf-path", default=None, help="Explicit .gguf model path (else env/default discovery).")
    parser.add_argument("--ollama-host", default=DEFAULT_OLLAMA_HOST, help="Live Ollama host for match_tags cases.")
    parser.add_argument("--ollama-model", default=DEFAULT_OLLAMA_MODEL, help="Default Ollama model for status cases.")
    args = parser.parse_args(argv)

    suites: list[str] = []
    for raw in args.suite:
        for part in str(raw).split(","):
            part = part.strip()
            if part and part not in suites:
                suites.append(part)
    if not suites:
        suites = list(DEFAULT_SUITE_ORDER)

    started = time.perf_counter()
    try:
        results = asyncio.run(_run(suites, args))
    except Exception as exc:  # noqa: BLE001 - still write an honest report
        results = [_result("harness", suites[0] if suites else "gguf", False, f"harness error: {exc}")]
    summary = summarise(results)
    model_file = find_gguf_model(args.gguf_path)
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "harness": "scripts/eval/run_eval.py",
        "suites_run": suites,
        "environment": {
            "gguf_model": str(model_file) if model_file else None,
            "ollama_host": args.ollama_host,
            "ollama_model": args.ollama_model,
        },
        "runtime_seconds": round(time.perf_counter() - started, 3),
        "summary": summary,
        "results": results,
    }
    print_results(results, summary)
    report_path = write_report(report, Path(args.report))
    print(f"Report written: {report_path}")
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

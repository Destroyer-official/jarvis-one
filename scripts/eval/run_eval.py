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
  stt             Speech fixtures (Windows SAPI `System.Speech` WAVs under
                  `golden/audio/`, re-synthesized on demand if missing)
                  transcribed *directly* through both real plugins:
                  `stt_sherpa` (sherpa-onnx Moonshine) and `stt_whisper`
                  (faster-whisper, local cache only). Each (phrase, engine)
                  pair gets word-error-rate (own Levenshtein implementation
                  over normalized tokens) plus an exact-match flag; a case
                  passes iff WER <= the golden `max_wer`.
  rerank          Fixed query/doc sets with known `expect_top1` ids. Docs are
                  fed to the real `memory_rerank` hybrid (RRF dense+BM25 ->
                  local cross-encoder) in a deliberately scrambled dense
                  order; a case passes iff the hybrid puts the target at
                  top-1. A BM25-only baseline ranking (the plugin's own
                  `bm25_scores`) is computed and reported alongside.

Usage (from the repo root, PowerShell):
    $env:PYTHONPATH='src'
    artifacts\\venv\\Scripts\\python.exe scripts\\eval\\run_eval.py
    artifacts\\venv\\Scripts\\python.exe scripts\\eval\\run_eval.py --suite gguf --suite memory
    artifacts\\venv\\Scripts\\python.exe scripts\\eval\\run_eval.py --suite stt --suite rerank
    artifacts\\venv\\Scripts\\python.exe scripts\\eval\\run_eval.py --report artifacts\\eval-report.json

Exit code is 0 iff every selected case passed, 1 otherwise. The full report
(per-case evidence included) is written as JSON to the --report path
(default: artifacts/eval-report.json). Runtime is dominated by the one-time
GGUF load plus a few short generations, the one-time MemoryAPI embedder load,
the local reranker load, and two short STT model loads; expect well under
6 minutes on this machine.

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
import re
import shutil
import subprocess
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

SUITES = ("gguf", "memory", "backend_status", "stt", "rerank")
# Default run order: lighter suites first. Each heavy suite also drops its
# backend/API and gc.collect()s on exit so the 1.1GB llama.cpp context and
# the torch/chroma memory tiers (memory embedder, reranker, whisper) are
# never held resident at the same time. GGUF runs before rerank/stt so the
# llama.cpp load gets a clean process heap (torch CPU caches from the
# reranker/whisper do not reliably return memory to the OS on Windows).
DEFAULT_SUITE_ORDER = ("memory", "backend_status", "gguf", "rerank", "stt")
CASE_FILES = {
    "gguf": "gguf_tool_schema.jsonl",
    "memory": "memory_recall.jsonl",
    "backend_status": "backend_status.jsonl",
    "stt": "stt_transcription.jsonl",
    "rerank": "rerank_hybrid.jsonl",
}
STT_ENGINES = ("sherpa", "whisper")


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


def load_stt_cases(path: Path) -> list[dict[str, Any]]:
    """Load + validate STT golden cases (phrase, wav fixture, WER budget)."""
    cases = load_jsonl(path)
    for case in cases:
        cid = str(case.get("id") or "?")
        if not str(case.get("reference_text") or "").strip():
            raise ValueError(f"{path}: case {cid!r} needs a non-empty reference_text")
        if not str(case.get("audio") or "").strip():
            raise ValueError(f"{path}: case {cid!r} needs an audio fixture path")
        max_wer = float(case.get("max_wer", 0.25))
        if not (0.0 <= max_wer <= 1.0):
            raise ValueError(f"{path}: case {cid!r} max_wer {max_wer} outside [0, 1]")
        for engine in case.get("engines") or []:
            if engine not in STT_ENGINES:
                raise ValueError(f"{path}: case {cid!r} unknown stt engine {engine!r} (want {STT_ENGINES!r})")
    return cases


def load_rerank_cases(path: Path) -> list[dict[str, Any]]:
    """Load + validate rerank golden cases (query, docs, scrambled dense order)."""
    cases = load_jsonl(path)
    for case in cases:
        cid = str(case.get("id") or "?")
        if not str(case.get("query") or "").strip():
            raise ValueError(f"{path}: case {cid!r} needs a non-empty query")
        docs = case.get("docs") or []
        if not isinstance(docs, list) or len(docs) < 2:
            raise ValueError(f"{path}: case {cid!r} needs at least 2 docs")
        doc_ids = [str(d.get("id") or "") for d in docs if isinstance(d, dict)]
        if len(doc_ids) != len(docs) or not all(doc_ids) or len(set(doc_ids)) != len(doc_ids):
            raise ValueError(f"{path}: case {cid!r} docs need unique non-empty ids")
        for doc in docs:
            if not str(doc.get("text") or "").strip():
                raise ValueError(f"{path}: case {cid!r} doc {doc.get('id')!r} needs text")
        expect_top1 = str(case.get("expect_top1") or "")
        if expect_top1 not in doc_ids:
            raise ValueError(f"{path}: case {cid!r} expect_top1 {expect_top1!r} is not a doc id")
        dense_order = [str(d) for d in (case.get("dense_order") or [])]
        if sorted(dense_order) != sorted(doc_ids):
            raise ValueError(f"{path}: case {cid!r} dense_order must be a permutation of the doc ids")
        if dense_order and dense_order[0] == expect_top1:
            raise ValueError(
                f"{path}: case {cid!r} dense_order must be deliberately scrambled "
                "(target must not already be dense top-1)"
            )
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


# ── STT scoring: normalization + Levenshtein WER (pure functions) ──────────

_ONES = [
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight",
    "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen",
    "sixteen", "seventeen", "eighteen", "nineteen",
]
_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_ABBREV = {"dr": "doctor", "mr": "mister", "mrs": "missus", "st": "saint"}


def _int_to_words(n: int) -> list[str]:
    """Cardinal words for 0..9999 (the range spoken digits take in fixtures)."""
    if n < 0 or n > 9999:
        return [str(n)]
    if n < 20:
        return [_ONES[n]]
    if n < 100:
        tens, rem = divmod(n, 10)
        return [_TENS[tens]] + ([_ONES[rem]] if rem else [])
    if n < 1000:
        hundreds, rem = divmod(n, 100)
        words = [_ONES[hundreds], "hundred"]
        return words + (_int_to_words(rem) if rem else [])
    thousands, rem = divmod(n, 1000)
    words = [_ONES[thousands], "thousand"]
    return words + (_int_to_words(rem) if rem else [])


def _digit_token_words(token: str) -> list[str]:
    """Words for a digit token, expanding clock-style compactions as times.

    ASR engines render spoken times inconsistently ("eight thirty" ->
    ``8:30`` / ``830`` / ``8 thirty``). A 3-4 digit token whose trailing two
    digits form a valid minute (00-59) and whose leading part is 1-12 is
    therefore read as hour+minute. Anything else is a plain cardinal.
    """
    if len(token) in (3, 4) and token.isdigit():
        hour, minute = int(token[:-2]), int(token[-2:])
        if 1 <= hour <= 12 and minute <= 59:
            return _int_to_words(hour) + _int_to_words(minute)
    return _int_to_words(int(token)) if token.isdigit() and len(token) <= 4 else [token]


def normalize_for_wer(text: str) -> list[str]:
    """Normalize a transcript/reference to comparable WER tokens.

    Lowercases, drops punctuation (tokenizing on non-alphanumerics, so
    ``o'clock`` -> ``o clock``), expands a small abbreviation set
    (``dr`` -> ``doctor``), and expands digit tokens to spoken words
    (``8:30`` -> ``eight thirty``, ``830`` -> ``eight thirty``,
    ``24`` -> ``twenty four``) so number *formatting* differences between
    engines are not counted as word errors. Word choices are untouched.
    """
    lowered = str(text or "").lower()
    # Colon times first: "8:30" is one time token, not two numbers.
    lowered = re.sub(
        r"(\d{1,2}):(\d{2})",
        lambda m: " ".join(_int_to_words(int(m.group(1))) + _int_to_words(int(m.group(2)))),
        lowered,
    )
    tokens: list[str] = []
    for token in re.findall(r"[a-z0-9]+", lowered):
        if token.isdigit():
            tokens.extend(_digit_token_words(token))
        else:
            tokens.append(_ABBREV.get(token, token))
    return tokens


def compute_wer(reference: str, hypothesis: str) -> dict[str, Any]:
    """Word error rate via Levenshtein DP over normalized tokens (own impl).

    Returns wer (= edits / ref_len, with an empty reference scoring 0.0 only
    when the hypothesis is also empty), edit counts split into
    substitutions/deletions/insertions, and the exact-match flag on the
    normalized token sequences.
    """
    ref = normalize_for_wer(reference)
    hyp = normalize_for_wer(hypothesis)
    n, m = len(ref), len(hyp)
    # dp[i][j] = Levenshtein(ref[:i], hyp[:j])
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        dp[i][0] = i
    for j in range(1, m + 1):
        dp[0][j] = j
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            cost = 0 if ref[i - 1] == hyp[j - 1] else 1
            dp[i][j] = min(dp[i - 1][j] + 1, dp[i][j - 1] + 1, dp[i - 1][j - 1] + cost)
    edits = dp[n][m]
    # Backtrace to split edits into substitutions / deletions / insertions.
    subs = dels = ins = 0
    i, j = n, m
    while i > 0 or j > 0:
        if i > 0 and j > 0 and ref[i - 1] == hyp[j - 1] and dp[i][j] == dp[i - 1][j - 1]:
            i, j = i - 1, j - 1
        elif i > 0 and j > 0 and dp[i][j] == dp[i - 1][j - 1] + 1:
            subs += 1
            i, j = i - 1, j - 1
        elif i > 0 and dp[i][j] == dp[i - 1][j] + 1:
            dels += 1
            i -= 1
        else:
            ins += 1
            j -= 1
    if n == 0:
        wer = 0.0 if m == 0 else 1.0
    else:
        wer = edits / n
    return {
        "wer": round(float(wer), 4),
        "edits": edits,
        "substitutions": subs,
        "deletions": dels,
        "insertions": ins,
        "ref_tokens": ref,
        "hyp_tokens": hyp,
        "ref_len": n,
        "hyp_len": m,
        "exact_match": ref == hyp,
    }


def score_stt_transcript(reference: str, transcript: str, case: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
    """Pass iff WER(reference, transcript) <= case max_wer (default 0.25)."""
    metrics = compute_wer(reference, transcript)
    max_wer = float(case.get("max_wer", 0.25))
    passed = metrics["wer"] <= max_wer
    detail = (
        f"WER={metrics['wer']:.3f} (edits S{metrics['substitutions']}/"
        f"D{metrics['deletions']}/I{metrics['insertions']} of {metrics['ref_len']} ref words, "
        f"max_wer={max_wer}), exact_match={metrics['exact_match']}"
    )
    if case.get("expect_exact_normalized") and not metrics["exact_match"]:
        passed = False
        detail += " (exact normalized match required but not met)"
    return passed, detail, metrics


def score_rerank_case(
    hybrid_ids: list[Any],
    bm25_ids: list[Any],
    case: dict[str, Any],
    *,
    available: bool = True,
    reranked: bool = True,
    reason: Optional[str] = None,
) -> tuple[bool, str, dict[str, Any]]:
    """Pass iff the hybrid ranking puts `expect_top1` at rank 1.

    `bm25_ids` is the BM25-only baseline ranking (advisory: reported in the
    metrics, never gates the pass/fail, which is purely the hybrid top-1).
    """
    expect_top1 = str(case.get("expect_top1") or "")
    hybrid_top1 = str(hybrid_ids[0]) if hybrid_ids else None
    bm25_top1 = str(bm25_ids[0]) if bm25_ids else None
    metrics = {
        "expect_top1": expect_top1,
        "hybrid_top1": hybrid_top1,
        "hybrid_top1_is_target": hybrid_top1 == expect_top1,
        "target_hybrid_rank": (
            next((i + 1 for i, d in enumerate(hybrid_ids) if str(d) == expect_top1), None)
        ),
        "bm25_top1": bm25_top1,
        "bm25_top1_is_target": bm25_top1 == expect_top1,
        "target_bm25_rank": (
            next((i + 1 for i, d in enumerate(bm25_ids) if str(d) == expect_top1), None)
        ),
        "available": bool(available),
        "reranked": bool(reranked),
    }
    if not available or not reranked:
        why = reason or "reranker unavailable / not reranked"
        return False, f"memory_rerank hybrid did not rerank: {why}", metrics
    if hybrid_top1 != expect_top1:
        return False, (
            f"hybrid top-1 is {hybrid_top1!r}, expected target {expect_top1!r} "
            f"(target hybrid rank={metrics['target_hybrid_rank']}, "
            f"bm25 top-1={bm25_top1!r})"
        ), metrics
    return True, (
        f"hybrid top-1={hybrid_top1!r} is the target (bm25-only top-1={bm25_top1!r}, "
        f"bm25 target rank={metrics['target_bm25_rank']})"
    ), metrics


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


# ── STT fixtures (Windows SAPI synthesis + stdlib WAV decode) ─────────────

def _ps_single_quoted(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def synthesize_sapi_wav(text: str, out_path: Path, timeout: float = 60.0) -> bool:
    """Synthesize speech to a WAV with Windows SAPI (System.Speech).

    Same mechanism as the sherpa proof fixture
    (``artifacts/sherpa_proof/sapi_phrase.wav``). Returns True only when a
    non-trivial WAV file was actually produced.
    """
    if sys.platform != "win32":
        return False
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    script = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$s.SetOutputToWaveFile({_ps_single_quoted(str(out_path))}); "
        f"$s.Speak({_ps_single_quoted(str(text))}); $s.Dispose()"
    )
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", script],
            capture_output=True, text=True, timeout=timeout,
        )
    except Exception:  # noqa: BLE001 - missing powershell etc: honest False
        return False
    return proc.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 1000


def _preferred_moonshine_dir(base: Optional[Path] = None) -> Optional[Path]:
    """First complete Moonshine sherpa dir under models/audio/sherpa/.

    The stt suite pins sherpa to Moonshine (base preferred, then tiny) so
    results do not drift with JARVIS_SHERPA_MODEL_DIR / other model dirs
    that happen to be present. Signature: tokens.txt + preprocess.onnx +
    an encoder file (Moonshine layout, distinct from transducer models).
    """
    root = Path(base) if base is not None else ROOT / "models" / "audio" / "sherpa"
    for name in ("sherpa-onnx-moonshine-base-en-int8", "sherpa-onnx-moonshine-tiny-en-int8"):
        candidate = root / name
        if (
            (candidate / "tokens.txt").is_file()
            and (candidate / "preprocess.onnx").is_file()
            and ((candidate / "encode.int8.onnx").is_file() or (candidate / "encode.onnx").is_file())
        ):
            return candidate
    return None


def ensure_stt_fixture(case: dict[str, Any], golden_dir: Path) -> Path:
    """Return the case's WAV fixture, creating it when missing.

    Reuse order for a missing fixture: the case's `reuse_existing` file
    (relative to the golden dir, e.g. the sherpa-proof SAPI phrase), then
    fresh Windows SAPI synthesis of `reference_text`. Raises
    FileNotFoundError (a per-case honest failure in the suite) otherwise.
    """
    golden_dir = Path(golden_dir)
    wav_path = golden_dir / str(case.get("audio") or "")
    if wav_path.is_file() and wav_path.stat().st_size > 1000:
        return wav_path
    reuse = str(case.get("reuse_existing") or "")
    if reuse:
        source = (golden_dir / reuse).resolve()
        if source.is_file() and source.stat().st_size > 1000:
            wav_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, wav_path)
            return wav_path
    if synthesize_sapi_wav(str(case.get("reference_text") or ""), wav_path):
        return wav_path
    raise FileNotFoundError(
        f"STT fixture missing and could not be synthesized via Windows SAPI: {wav_path} "
        f"(reuse_existing={reuse or None!r})"
    )


def load_wav_mono_16k(path: Path) -> tuple[Any, dict[str, Any]]:
    """Decode a PCM WAV (stdlib `wave`) to mono float32 samples at 16 kHz.

    Supports 8/16/32-bit PCM, any channel count (downmixed). Resampling to
    16 kHz is linear interpolation, matching the sherpa plugin's own
    resampler. Returns (samples, info) — numpy is imported lazily so the
    harness loaders/scorers stay import-light.
    """
    import wave as _wave

    import numpy as np

    path = Path(path)
    with _wave.open(str(path), "rb") as handle:
        channels = handle.getnchannels()
        sampwidth = handle.getsampwidth()
        sample_rate = handle.getframerate()
        n_frames = handle.getnframes()
        raw = handle.readframes(n_frames)
    if sampwidth == 1:
        samples = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif sampwidth == 2:
        samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif sampwidth == 4:
        samples = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        raise ValueError(f"unsupported WAV sample width {sampwidth} bytes in {path}")
    if channels > 1:
        usable = (samples.size // channels) * channels
        samples = samples[:usable].reshape(-1, channels).mean(axis=1)
    samples = np.ascontiguousarray(samples, dtype=np.float32)
    if sample_rate != 16000 and samples.size:
        duration = samples.size / float(sample_rate)
        n_out = max(1, int(round(duration * 16000)))
        samples = np.interp(
            np.linspace(0.0, duration, n_out, endpoint=False),
            np.linspace(0.0, duration, samples.size, endpoint=False),
            samples,
        ).astype(np.float32)
    info = {
        "path": str(path),
        "input_sample_rate": int(sample_rate),
        "input_channels": int(channels),
        "sampwidth": int(sampwidth),
        "n_frames": int(n_frames),
        "duration_seconds": round(n_frames / float(sample_rate), 3) if sample_rate else 0.0,
        "output_sample_rate": 16000,
    }
    return np.ascontiguousarray(samples, dtype=np.float32), info


async def run_stt_suite(
    cases: list[dict[str, Any]],
    golden_dir: Path,
    whisper_model: str = "base",
) -> list[dict[str, Any]]:
    """Transcribe each SAPI fixture with BOTH real STT plugins, directly.

    One result per (case, engine): `stt_sherpa` (Moonshine via sherpa-onnx)
    and `stt_whisper` (faster-whisper, forced `local_files_only` by clearing
    `allow_model_download` after setup). Unavailable engines fail their
    cases honestly with the concrete load/status reason.
    """
    from jarvis_one.platform.events import EventBus
    from jarvis_one.platform.plugin import PluginContext
    from jarvis_one.platform.voice import SAMPLE_RATE, AudioChunk

    golden_dir = Path(golden_dir)
    moonshine_dir = _preferred_moonshine_dir()
    context_settings: dict[str, Any] = {
        "voice": {"stt_model": whisper_model, "allow_model_download": False}
    }
    if moonshine_dir is not None:
        context_settings["stt_sherpa"] = {"model_dir": str(moonshine_dir)}
    context = PluginContext(settings=context_settings, events=EventBus())
    plugins: dict[str, Any] = {}
    engine_errors: dict[str, str] = {}
    try:
        from jarvis_one.plugins.stt_sherpa.plugin import SherpaSTTPlugin

        sherpa = SherpaSTTPlugin(model_dir=moonshine_dir) if moonshine_dir else SherpaSTTPlugin()
        if moonshine_dir is not None:
            # Pin to Moonshine for this suite: setup() would otherwise let
            # JARVIS_SHERPA_MODEL_DIR override the constructor/config choice.
            saved_env = os.environ.pop("JARVIS_SHERPA_MODEL_DIR", None)
            try:
                await sherpa.setup(context)
            finally:
                if saved_env is not None:
                    os.environ["JARVIS_SHERPA_MODEL_DIR"] = saved_env
        else:
            await sherpa.setup(context)
        plugins["sherpa"] = sherpa
    except Exception as exc:  # noqa: BLE001 - per-engine honest failure, keep going
        engine_errors["sherpa"] = f"sherpa plugin setup failed: {exc}"
    try:
        from jarvis_one.plugins.stt_whisper.plugin import WhisperSTTPlugin

        whisper = WhisperSTTPlugin()
        await whisper.setup(context)
        whisper.allow_model_download = False  # local cache only, whatever env/config said
        plugins["whisper"] = whisper
    except Exception as exc:  # noqa: BLE001
        engine_errors["whisper"] = f"whisper plugin setup failed: {exc}"

    def _engine_evidence(engine: str) -> dict[str, Any]:
        plugin = plugins.get(engine)
        if plugin is None:
            return {"engine": engine, "error": engine_errors.get(engine)}
        if engine == "sherpa":
            status = plugin.status()
            return {
                "engine": engine,
                "available": status.get("available"),
                "reason": status.get("reason"),
                "model_type": status.get("model_type"),
                "model_dir": status.get("model_dir"),
                "sherpa_onnx_version": status.get("sherpa_onnx_version"),
            }
        return {
            "engine": engine,
            "model_name": getattr(plugin, "model_name", None),
            "device": getattr(plugin, "device", None),
            "compute_type": getattr(plugin, "compute_type", None),
            "allow_model_download": bool(getattr(plugin, "allow_model_download", False)),
            "load_error": getattr(plugin, "_load_error", None),
        }

    audio_cache: dict[str, tuple[Any, dict[str, Any]]] = {}
    audio_errors: dict[str, str] = {}
    results: list[dict[str, Any]] = []
    try:
        for case in cases:
            case_id = str(case.get("id", "?"))
            engines = [str(e) for e in (case.get("engines") or list(STT_ENGINES))]
            # Resolve/load the fixture once per case (generation is on-demand).
            try:
                wav_path = ensure_stt_fixture(case, golden_dir)
                if str(wav_path) not in audio_cache and str(wav_path) not in audio_errors:
                    try:
                        audio_cache[str(wav_path)] = load_wav_mono_16k(wav_path)
                    except Exception as exc:  # noqa: BLE001
                        audio_errors[str(wav_path)] = f"failed to decode WAV fixture {wav_path}: {exc}"
            except Exception as exc:  # noqa: BLE001
                wav_path = golden_dir / str(case.get("audio") or "")
                audio_errors[str(wav_path)] = str(exc)
            for engine in engines:
                started = time.perf_counter()
                result_id = f"{case_id}@{engine}"
                plugin = plugins.get(engine)
                if plugin is None:
                    results.append(_result(
                        result_id, "stt", False,
                        engine_errors.get(engine, f"{engine} plugin unavailable"),
                        evidence={"engine": _engine_evidence(engine)},
                        elapsed=time.perf_counter() - started,
                    ))
                    continue
                if str(wav_path) in audio_errors:
                    results.append(_result(
                        result_id, "stt", False, audio_errors[str(wav_path)],
                        evidence={"engine": _engine_evidence(engine), "audio": str(wav_path)},
                        elapsed=time.perf_counter() - started,
                    ))
                    continue
                samples, audio_info = audio_cache[str(wav_path)]
                try:
                    transcribed = await plugin.transcribe(
                        AudioChunk(samples=samples, sample_rate=SAMPLE_RATE),
                        language="en",
                    )
                    transcript = str(getattr(transcribed, "text", "") or "")
                    load_error = getattr(plugin, "_load_error", None)
                    if load_error and (engine == "whisper" and getattr(plugin, "model", None) is None):
                        raise RuntimeError(f"{engine} model unavailable: {load_error}")
                    if engine == "sherpa":
                        status = plugin.status()
                        if not status.get("available"):
                            raise RuntimeError(f"sherpa unavailable: {status.get('reason')}")
                    passed, detail, metrics = score_stt_transcript(
                        str(case.get("reference_text") or ""), transcript, case
                    )
                    evidence = {
                        "engine": _engine_evidence(engine),
                        "audio": audio_info,
                        "reference_text": case.get("reference_text"),
                        "transcript": transcript,
                        "confidence": getattr(transcribed, "confidence", None),
                        "language": getattr(transcribed, "language", None),
                        "wer": metrics["wer"],
                        "edits": {
                            "total": metrics["edits"],
                            "substitutions": metrics["substitutions"],
                            "deletions": metrics["deletions"],
                            "insertions": metrics["insertions"],
                        },
                        "exact_match": metrics["exact_match"],
                        "normalized_reference": metrics["ref_tokens"],
                        "normalized_transcript": metrics["hyp_tokens"],
                    }
                    results.append(_result(
                        result_id, "stt", passed,
                        f"{detail}; transcript={transcript!r}",
                        evidence=evidence,
                        elapsed=time.perf_counter() - started,
                    ))
                except Exception as exc:  # noqa: BLE001 - honest per-engine failure
                    results.append(_result(
                        result_id, "stt", False, f"{engine} transcription failed: {exc}",
                        evidence={
                            "engine": _engine_evidence(engine),
                            "audio": audio_info,
                            "reference_text": case.get("reference_text"),
                        },
                        elapsed=time.perf_counter() - started,
                    ))
    finally:
        # Release both STT model handles before any later suite loads its own.
        for plugin in plugins.values():
            try:
                plugin.model = None
            except Exception:  # noqa: BLE001
                pass
        plugins.clear()
        gc.collect()
    return results


async def run_rerank_suite(cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Real `memory_rerank` hybrid over fixed doc sets, scrambled dense order.

    Per case: the golden `dense_order` (target deliberately NOT first) is fed
    as the dense ranking; a BM25-only baseline is computed with the plugin's
    own `bm25_scores`; the case passes iff the hybrid (RRF + local
    cross-encoder) puts `expect_top1` at top-1. Scores/ranks are evidence.
    """
    from jarvis_one.plugins.memory_rerank.plugin import MemoryRerankPlugin, bm25_scores

    plugin = MemoryRerankPlugin()
    status_before = plugin.model_status()
    results: list[dict[str, Any]] = []
    try:
        for case in cases:
            started = time.perf_counter()
            case_id = str(case.get("id", "?"))
            query = str(case.get("query") or "")
            docs = case.get("docs") or []
            text_by_id = {str(d["id"]): str(d.get("text") or "") for d in docs}
            doc_ids = [str(d["id"]) for d in docs]
            dense_order = [str(d) for d in (case.get("dense_order") or doc_ids)]
            bm25_all = bm25_scores(query, [text_by_id[i] for i in doc_ids])
            bm25_score_by_id = dict(zip(doc_ids, bm25_all))
            bm25_ranked_ids = [
                doc_ids[i]
                for i in sorted(range(len(doc_ids)), key=lambda i: -bm25_all[i])
            ]
            top_n = int(case.get("top_k") or case.get("top_n") or 3)
            fusion_raw = case.get("fusion_top_n")
            try:
                hybrid = await asyncio.to_thread(
                    plugin.hybrid_sync,
                    query,
                    [{"id": doc_id, "text": text_by_id[doc_id]} for doc_id in dense_order],
                    None,
                    top_n=top_n,
                    fusion_top_n=int(fusion_raw) if fusion_raw is not None else None,
                )
            except Exception as exc:  # noqa: BLE001 - honest per-case failure
                results.append(_result(
                    case_id, "rerank", False, f"hybrid rerank failed: {exc}",
                    evidence={
                        "query": query,
                        "expect_top1": case.get("expect_top1"),
                        "dense_order": dense_order,
                        "bm25_ranking": [
                            {"id": i, "score": round(float(bm25_score_by_id[i]), 4)}
                            for i in bm25_ranked_ids
                        ],
                        "model_status_before": status_before,
                    },
                    elapsed=time.perf_counter() - started,
                ))
                continue
            hybrid_results = hybrid.get("results") or []
            hybrid_ids = [r.get("id") for r in hybrid_results]
            passed, detail, metrics = score_rerank_case(
                hybrid_ids, bm25_ranked_ids, case,
                available=bool(hybrid.get("available")),
                reranked=bool(hybrid.get("reranked")),
                reason=hybrid.get("reason"),
            )
            top_line = ""
            if hybrid_results and isinstance(hybrid_results[0].get("score"), (int, float)):
                top_line = f" top1_score={hybrid_results[0]['score']:.4f}"
            results.append(_result(
                case_id, "rerank", passed, f"{detail}{top_line}",
                evidence={
                    "query": query,
                    "expect_top1": case.get("expect_top1"),
                    "dense_order": dense_order,
                    "bm25_ranking": [
                        {"id": i, "score": round(float(bm25_score_by_id[i]), 4)}
                        for i in bm25_ranked_ids
                    ],
                    "bm25_top1": bm25_ranked_ids[0] if bm25_ranked_ids else None,
                    "hybrid_results": [
                        {
                            "id": r.get("id"),
                            "score": r.get("score"),
                            "rrf_score": r.get("rrf_score"),
                            "dense_rank": r.get("dense_rank"),
                            "bm25_rank": r.get("bm25_rank"),
                            "bm25_score": r.get("bm25_score"),
                            "fusion_rank": r.get("fusion_rank"),
                            "text": str(r.get("text") or "")[:200],
                        }
                        for r in hybrid_results
                    ],
                    "fused_order": [f.get("id") for f in (hybrid.get("fused") or [])],
                    "available": hybrid.get("available"),
                    "reranked": hybrid.get("reranked"),
                    "reason": hybrid.get("reason"),
                    "model_path": hybrid.get("model_path"),
                    "model_loaded": hybrid.get("model_loaded"),
                    "model_status_before": status_before,
                    "metrics": metrics,
                },
                elapsed=time.perf_counter() - started,
            ))
    finally:
        try:
            await plugin.teardown()
        except Exception:  # noqa: BLE001
            plugin._cross_encoder = None  # noqa: SLF001 - deliberate teardown
        gc.collect()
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
        if result["passed"] is False and result["suite"] == "stt":
            evidence = result.get("evidence") or {}
            if evidence.get("reference_text"):
                print(f"       reference: {evidence['reference_text']!r}")
            if evidence.get("transcript"):
                print(f"       transcript: {evidence['transcript']!r}")
    print(
        f"SUMMARY: {summary['passed']}/{summary['total']} passed, "
        f"{summary['failed']} failed (pass_rate={summary['pass_rate']})"
    )
    for suite, bucket in sorted(summary["by_suite"].items()):
        print(f"  {suite}: {bucket['passed']}/{bucket['total']} passed")


def _load_cases(suite: str, golden_dir: Path) -> list[dict[str, Any]]:
    path = golden_dir / CASE_FILES[suite]
    if suite == "stt":
        return load_stt_cases(path)
    if suite == "rerank":
        return load_rerank_cases(path)
    return load_jsonl(path)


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
        elif suite == "stt":
            results.extend(await run_stt_suite(
                cases, golden_dir=golden_dir, whisper_model=args.whisper_model,
            ))
        elif suite == "rerank":
            results.extend(await run_rerank_suite(cases))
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
    parser.add_argument("--whisper-model", default="base", help="faster-whisper model for the stt suite (local cache only).")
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
            "whisper_model": args.whisper_model,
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

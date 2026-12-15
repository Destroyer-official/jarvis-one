"""Unit tests for the offline eval harness in scripts/eval/run_eval.py.

The loader/scoring tests use tiny fake cases (structure only, no model or
network). One real smoke test runs the harness `main()` against a real
MemoryAPI (temp store) and a real dead-Ollama-host probe, asserting that a
report file is created with the expected summary shape. The GGUF/Ollama-live
suites are exercised by running scripts/eval/run_eval.py itself, not here.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HARNESS_PATH = ROOT / "scripts" / "eval" / "run_eval.py"
GOLDEN_DIR = ROOT / "scripts" / "eval" / "golden"


@pytest.fixture(scope="module")
def harness():
    spec = importlib.util.spec_from_file_location("jarvis_eval_run_eval", HARNESS_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ── loaders ────────────────────────────────────────────────────────────────

def test_load_jsonl_parses_and_skips_blanks(harness, tmp_path):
    path = tmp_path / "cases.jsonl"
    path.write_text(
        '# comment\n\n{"id": "a", "x": 1}\n{"id": "b", "x": 2}\n', encoding="utf-8"
    )
    cases = harness.load_jsonl(path)
    assert [c["id"] for c in cases] == ["a", "b"]


def test_load_jsonl_rejects_bad_json(harness, tmp_path):
    path = tmp_path / "bad.jsonl"
    path.write_text('{"id": "a"}\nnot json\n', encoding="utf-8")
    with pytest.raises(ValueError, match="invalid JSON"):
        harness.load_jsonl(path)


def test_load_jsonl_rejects_non_object(harness, tmp_path):
    path = tmp_path / "bad2.jsonl"
    path.write_text("[1, 2, 3]\n", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON object"):
        harness.load_jsonl(path)


def test_golden_datasets_exist_and_parse(harness):
    for suite, filename in harness.CASE_FILES.items():
        cases = harness.load_jsonl(GOLDEN_DIR / filename)
        assert cases, f"{suite} golden file is empty"
        ids = [c["id"] for c in cases]
        assert len(ids) == len(set(ids)), f"{suite} golden ids must be unique"
        assert all(isinstance(c.get("id"), str) and c["id"] for c in cases)

    gguf = harness.load_jsonl(GOLDEN_DIR / harness.CASE_FILES["gguf"])
    for case in gguf:
        assert case["prompt"], case["id"]
        assert case["schema"]["type"] == "object" and case["schema"]["required"], case["id"]

    memory = harness.load_jsonl(GOLDEN_DIR / harness.CASE_FILES["memory"])
    for case in memory:
        assert case["store"] and case["recall_query"] and case["expect_contains"], case["id"]

    status = harness.load_jsonl(GOLDEN_DIR / harness.CASE_FILES["backend_status"])
    assert any(
        c.get("expect_available") is False and c.get("host") for c in status
    ), "need a dead-host honesty case"
    assert any(c.get("match_tags") for c in status), "need a live-host match_tags case"


def test_find_gguf_model_prefers_explicit(harness, tmp_path):
    model = tmp_path / "tiny.gguf"
    model.write_bytes(b"GGUF")
    assert harness.find_gguf_model(str(model), repo_root=tmp_path) == model
    assert harness.find_gguf_model(str(tmp_path / "absent.gguf"), repo_root=tmp_path) is None


# ── schema validation / JSON scoring (fake cases) ──────────────────────────

SCHEMA = {
    "type": "object",
    "properties": {
        "tool": {"type": "string"},
        "arguments": {
            "type": "object",
            "properties": {"n": {"type": "integer"}},
            "required": ["n"],
        },
        "mode": {"type": "string", "enum": ["fast", "slow"]},
    },
    "required": ["tool", "arguments"],
}


def test_validate_schema_pass(harness):
    value = {"tool": "t", "arguments": {"n": 3}, "mode": "fast"}
    assert harness.validate_against_schema(value, SCHEMA) == []


def test_validate_schema_failures(harness):
    # missing required (top-level and nested), wrong type, enum violation;
    # bool must not pass as integer.
    errors = harness.validate_against_schema({"arguments": {"n": True}}, SCHEMA)
    joined = " ".join(errors)
    assert "tool" in joined and "integer" in joined
    errors = harness.validate_against_schema(
        {"tool": "t", "arguments": {"n": 1}, "mode": "medium"}, SCHEMA
    )
    assert any("enum" in e for e in errors)


def test_score_json_content_pass(harness):
    case = {"schema": SCHEMA, "expect_paths": {"arguments.n": 3}, "expect_equals": {"tool": "t"}}
    scored = harness.score_json_content(
        '{"tool": "t", "arguments": {"n": 3}, "mode": "slow"}', case
    )
    assert scored["passed"] is True
    assert scored["parsed"]["arguments"]["n"] == 3


def test_score_json_content_rejects_non_json_and_bad_values(harness):
    case = {"schema": SCHEMA, "expect_equals": {"tool": "t"}}
    assert harness.score_json_content("not json at all", case)["passed"] is False
    wrong = harness.score_json_content('{"tool": "other", "arguments": {"n": 1}}', case)
    assert wrong["passed"] is False
    assert "tool" in wrong["detail"]


# ── memory / status scoring (fake cases) ───────────────────────────────────

def test_score_memory_hits(harness):
    case = {"expect_contains": ["teal"], "expect_absent": ["crimson"]}
    assert harness.score_memory_hits(["the color is TEAL"], case)[0] is True
    passed, detail = harness.score_memory_hits(["crimson compass"], case)
    assert passed is False and "teal" in detail and "crimson" in detail


def test_score_status_case_dead_and_match_tags(harness):
    dead = {"expect_available": False, "expect_reason_nonempty": True}
    status = {"available": False, "reason": "All connection attempts failed"}
    assert harness.score_status_case(status, None, dead)[0] is True
    lying = {"available": True, "reason": "Ollama reachable and model present"}
    assert harness.score_status_case(lying, None, dead)[0] is False

    match = {"model": "qwen2.5:3b", "match_tags": True}
    absent_reason = "Ollama reachable but model qwen2.5:3b is not pulled (run: ollama pull qwen2.5:3b)"
    assert harness.score_status_case(
        {"available": False, "reason": absent_reason}, [], match
    )[0] is True
    assert harness.score_status_case(
        {"available": True, "reason": "Ollama reachable and model present"},
        ["qwen2.5:3b"], match,
    )[0] is True
    # Backend claiming available while raw tags disagree must fail.
    assert harness.score_status_case(
        {"available": True, "reason": "Ollama reachable and model present"}, [], match
    )[0] is False
    # Unreachable live host must fail the match_tags case.
    assert harness.score_status_case(status, None, match)[0] is False


def test_model_present_in_tags(harness):
    payload = {"models": [{"name": "qwen2.5:3b"}]}
    assert harness.model_present_in_tags(payload, "qwen2.5:3b") is True
    assert harness.model_present_in_tags(payload, "qwen2.5") is True
    assert harness.model_present_in_tags(payload, "llama3:8b") is False
    assert harness.model_present_in_tags(None, "qwen2.5:3b") is False


def test_summarise_counts(harness):
    results = [
        {"suite": "gguf", "passed": True},
        {"suite": "gguf", "passed": False},
        {"suite": "memory", "passed": True},
    ]
    summary = harness.summarise(results)
    assert summary["total"] == 3
    assert summary["passed"] == 2
    assert summary["failed"] == 1
    assert summary["by_suite"]["gguf"] == {"total": 2, "passed": 1, "failed": 1}
    assert summary["by_suite"]["memory"] == {"total": 1, "passed": 1, "failed": 0}


# ── real smoke: report creation via main() on real MemoryAPI + dead probe ──

@pytest.mark.slow
@pytest.mark.integration
def test_real_smoke_report_creation(harness, tmp_path):
    golden = tmp_path / "golden"
    golden.mkdir()
    (golden / harness.CASE_FILES["memory"]).write_text(
        json.dumps({
            "id": "mem.smoke",
            "session_id": "eval-smoke",
            "store": [{
                "session_id": "eval-smoke",
                "user_input": "My favorite color is teal.",
                "assistant_response": "Teal it is.",
                "facts": [{"key": "fav_color", "value": "teal", "category": "preference"}],
            }],
            "recall_query": "favorite color",
            "tier": "all",
            "top_k": 5,
            "expect_contains": ["teal"],
        }) + "\n",
        encoding="utf-8",
    )
    (golden / harness.CASE_FILES["backend_status"]).write_text(
        json.dumps({
            "id": "status.dead_host_unavailable",
            "host": "http://127.0.0.1:9",
            "model": "qwen2.5:3b",
            "expect_available": False,
            "expect_reason_nonempty": True,
        }) + "\n",
        encoding="utf-8",
    )
    report_path = tmp_path / "eval-report.json"
    # Run the real CLI in a subprocess: MemoryAPI's Rust tokenizer stack is
    # unreliable when embedded in the pytest process on this machine, while
    # the standalone harness runs it fine. This is still a real end-to-end
    # smoke (real MemoryAPI temp store + real dead-Ollama-host probe).
    env = {
        **os.environ,
        "PYTHONPATH": str(ROOT / "src"),
        "TOKENIZERS_PARALLELISM": "false",
    }
    proc = subprocess.run(
        [
            sys.executable, str(HARNESS_PATH),
            "--golden-dir", str(golden),
            "--suite", "memory",
            "--suite", "backend_status",
            "--report", str(report_path),
        ],
        cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=300,
    )
    assert proc.returncode == 0, (
        f"harness exited {proc.returncode}\nstdout tail:\n{proc.stdout[-3000:]}"
        f"\nstderr tail:\n{proc.stderr[-3000:]}"
    )
    assert report_path.is_file()
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["summary"]["total"] == 2
    assert report["summary"]["passed"] == 2
    assert report["summary"]["failed"] == 0
    assert set(report["summary"]["by_suite"]) == {"memory", "backend_status"}
    assert {r["id"] for r in report["results"]} == {
        "mem.smoke", "status.dead_host_unavailable",
    }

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

    stt = harness.load_stt_cases(GOLDEN_DIR / harness.CASE_FILES["stt"])
    assert len(stt) >= 3, "need at least 3 synthesized STT phrases"
    for case in stt:
        assert case["reference_text"] and case["audio"], case["id"]
        assert sorted(case.get("engines") or []) == ["sherpa", "whisper"], case["id"]
        assert (GOLDEN_DIR / case["audio"]).stat().st_size > 1000, case["id"]
    joined_refs = " ".join(c["reference_text"].lower() for c in stt)
    assert "eight thirty" in joined_refs, "need a spoken-number phrase"
    assert "sarah mitchell" in joined_refs and "lisbon" in joined_refs, "need a name/city phrase"

    rerank = harness.load_rerank_cases(GOLDEN_DIR / harness.CASE_FILES["rerank"])
    assert rerank, "rerank golden file is empty"
    for case in rerank:
        doc_ids = [d["id"] for d in case["docs"]]
        assert case["expect_top1"] in doc_ids, case["id"]
        assert sorted(case["dense_order"]) == sorted(doc_ids), case["id"]
        assert case["dense_order"][0] != case["expect_top1"], (
            f"{case['id']}: dense order must be deliberately scrambled"
        )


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


# ── STT / rerank loaders, WER + rerank scoring (fake/structure only) ───────

def test_load_stt_cases_validates(harness, tmp_path):
    good = tmp_path / "stt.jsonl"
    good.write_text(json.dumps({
        "id": "stt.x", "audio": "audio/x.wav", "reference_text": "hello world",
        "max_wer": 0.25, "engines": ["sherpa", "whisper"],
    }) + "\n", encoding="utf-8")
    assert harness.load_stt_cases(good)[0]["id"] == "stt.x"

    for bad in (
        {"id": "stt.no_ref", "audio": "audio/x.wav"},
        {"id": "stt.no_audio", "reference_text": "hello"},
        {"id": "stt.bad_wer", "audio": "a.wav", "reference_text": "hi", "max_wer": 2},
        {"id": "stt.bad_engine", "audio": "a.wav", "reference_text": "hi", "engines": ["bogus"]},
    ):
        path = tmp_path / "bad_stt.jsonl"
        path.write_text(json.dumps(bad) + "\n", encoding="utf-8")
        with pytest.raises(ValueError):
            harness.load_stt_cases(path)


def test_load_rerank_cases_validates_scrambled_order(harness, tmp_path):
    base = {
        "id": "rerank.x", "query": "where is the code?",
        "expect_top1": "doc-target",
        "docs": [
            {"id": "doc-target", "text": "the code is amber lantern"},
            {"id": "doc-other", "text": "unrelated baking recipe"},
        ],
        "dense_order": ["doc-other", "doc-target"],
    }
    good = tmp_path / "rerank.jsonl"
    good.write_text(json.dumps(base) + "\n", encoding="utf-8")
    assert harness.load_rerank_cases(good)[0]["id"] == "rerank.x"

    for mutate in (
        lambda c: c.update({"expect_top1": "doc-missing"}),
        lambda c: c.update({"dense_order": ["doc-target", "doc-other"]}),  # not scrambled
        lambda c: c.update({"dense_order": ["doc-other"]}),  # not a permutation
        lambda c: c.update({"docs": c["docs"] + [{"id": "doc-target", "text": "dup"}]}),
    ):
        import copy

        bad = copy.deepcopy(base)
        mutate(bad)
        path = tmp_path / "bad_rerank.jsonl"
        path.write_text(json.dumps(bad) + "\n", encoding="utf-8")
        with pytest.raises(ValueError):
            harness.load_rerank_cases(path)


def test_normalize_for_wer_numbers_abbrev_punct(harness):
    assert harness.normalize_for_wer("Please set a reminder for 8:30 in the morning.") == [
        "please", "set", "a", "reminder", "for", "eight", "thirty", "in", "the", "morning",
    ]
    assert harness.normalize_for_wer("eight 830 thirty") == ["eight", "eight", "thirty", "thirty"]
    assert harness.normalize_for_wer("There are 24 chairs, Dr. Smith!") == [
        "there", "are", "twenty", "four", "chairs", "doctor", "smith",
    ]
    assert harness.normalize_for_wer("three o'clock") == ["three", "o", "clock"]
    assert harness.normalize_for_wer("") == []


def test_compute_wer_exact_sub_del_ins(harness):
    exact = harness.compute_wer("The Quick brown fox.", "the quick brown fox")
    assert exact["wer"] == 0.0 and exact["edits"] == 0 and exact["exact_match"] is True

    sub = harness.compute_wer("set a reminder for eight thirty", "set a reminder for eight twenty")
    assert sub["edits"] == 1 and sub["substitutions"] == 1 and sub["deletions"] == 0
    assert sub["insertions"] == 0 and sub["wer"] == round(1 / 6, 4) and sub["exact_match"] is False

    dele = harness.compute_wer("the quick brown fox jumps", "the quick fox jumps")
    assert dele["deletions"] == 1 and dele["edits"] == 1

    ins = harness.compute_wer("the quick fox", "the quick brown fox")
    assert ins["insertions"] == 1 and ins["edits"] == 1

    empty = harness.compute_wer("", "")
    assert empty["wer"] == 0.0 and empty["exact_match"] is True
    noisy = harness.compute_wer("", "hello")
    assert noisy["wer"] == 1.0 and noisy["insertions"] == 1


def test_score_stt_transcript_threshold_and_exact_flag(harness):
    case = {"max_wer": 0.25}
    passed, detail, metrics = harness.score_stt_transcript(
        "Please set a reminder for eight thirty", "Please set a reminder for 8:30.", case
    )
    assert passed is True and metrics["exact_match"] is True and "WER=0.000" in detail

    passed, detail, _ = harness.score_stt_transcript(
        "the quick brown fox jumps over the lazy dog", "completely different words here now ok", case
    )
    assert passed is False and "max_wer" in detail

    strict = {"max_wer": 1.0, "expect_exact_normalized": True}
    passed, _, _ = harness.score_stt_transcript("hello world", "hello there", strict)
    assert passed is False


def test_score_rerank_case_top1_and_bm25_baseline(harness):
    case = {"expect_top1": "doc-target"}
    passed, detail, metrics = harness.score_rerank_case(
        ["doc-target", "doc-other"], ["doc-other", "doc-target"], case
    )
    assert passed is True
    assert metrics["hybrid_top1_is_target"] is True
    assert metrics["bm25_top1"] == "doc-other" and metrics["bm25_top1_is_target"] is False
    assert metrics["target_bm25_rank"] == 2 and "bm25-only top-1" in detail

    passed, detail, metrics = harness.score_rerank_case(
        ["doc-other", "doc-target"], ["doc-target", "doc-other"], case
    )
    assert passed is False and metrics["target_hybrid_rank"] == 2

    # Fusion-only output (reranker unavailable) must never pass as reranked.
    passed, detail, metrics = harness.score_rerank_case(
        ["doc-target"], ["doc-target"], case,
        available=False, reranked=False, reason="model missing",
    )
    assert passed is False and "did not rerank" in detail


def test_load_wav_mono_16k_resamples_and_downmixes(harness, tmp_path):
    import struct
    import wave

    path = tmp_path / "tiny.wav"
    frames = b"".join(struct.pack("<hh", 1000, -1000) for _ in range(22050))  # 1s stereo @22050
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(22050)
        handle.writeframes(frames)
    samples, info = harness.load_wav_mono_16k(path)
    assert info["input_sample_rate"] == 22050 and info["input_channels"] == 2
    assert info["output_sample_rate"] == 16000
    assert abs(len(samples) - 16000) <= 2


def test_preferred_moonshine_dir_prefers_base_then_tiny(harness, tmp_path):
    def _moonshine(base, name):
        directory = base / name
        directory.mkdir(parents=True)
        for filename in ("tokens.txt", "preprocess.onnx", "encode.int8.onnx"):
            (directory / filename).write_bytes(b"x")
        return directory

    tiny = _moonshine(tmp_path, "sherpa-onnx-moonshine-tiny-en-int8")
    assert harness._preferred_moonshine_dir(tmp_path) == tiny
    base = _moonshine(tmp_path, "sherpa-onnx-moonshine-base-en-int8")
    assert harness._preferred_moonshine_dir(tmp_path) == base
    assert harness._preferred_moonshine_dir(tmp_path / "absent") is None


def test_ensure_stt_fixture_reuses_existing_file(harness, tmp_path):
    golden = tmp_path / "golden"
    (golden / "audio").mkdir(parents=True)
    existing = golden / "audio" / "x.wav"
    existing.write_bytes(b"RIFF" + b"\0" * 2000)
    case = {"audio": "audio/x.wav", "reference_text": "hello"}
    assert harness.ensure_stt_fixture(case, golden) == existing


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

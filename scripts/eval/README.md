# Offline evaluation harness (`scripts/eval/`)

Deterministic-first evaluation for JARVIS ONE — no LLM judge required.
Every suite runs against the **real** backends/APIs and asserts on
programmatically checkable outcomes (parseable JSON against a schema,
memory hit contents, backend status vs. raw `/api/tags` ground truth).

## Suites

| Suite | Golden file | What runs for real |
| --- | --- | --- |
| `gguf` | `golden/gguf_tool_schema.jsonl` | Local GGUF (`llama-cpp-python`) via `GGUFChatBackend.generate(json_schema=...)` — a llama.cpp grammar is built from each case's schema. Pass = parseable JSON + schema subset (`type`/`required`/`properties`/`items`/`enum`) + `expect_equals`/`expect_paths`. |
| `memory` | `golden/memory_recall.jsonl` | Real `MemoryAPI` rooted in a fresh temp dir. `remember(...)` stores turns/facts under a per-case session, `recall(...)` must contain all `expect_contains` and none of `expect_absent`. |
| `backend_status` | `golden/backend_status.jsonl` | Real `OllamaChatBackend.status()` (probes Ollama `/api/tags`). Dead host must report `available: false` + a reason; live-host cases are cross-checked against an independent raw `GET /api/tags` — the backend must report available iff the model truly appears in the tags (honest "not pulled" otherwise). |
| `stt` | `golden/stt_transcription.jsonl` + `golden/audio/*.wav` | Windows SAPI (`System.Speech`) speech fixtures transcribed **directly** through both real plugins: `stt_sherpa` (sherpa-onnx Moonshine) and `stt_whisper` (faster-whisper, local cache only — `allow_model_download` is forced off). One result per (phrase, engine): own Levenshtein **WER** over normalized tokens (case/punctuation folded, digit tokens expanded to words incl. clock times like `8:30`/`830` → "eight thirty") + exact-match flag. Pass = WER ≤ golden `max_wer`. Missing fixtures are re-created on demand (reuse of `artifacts/sherpa_proof/sapi_phrase.wav` for the fox phrase, else fresh SAPI synthesis). |
| `rerank` | `golden/rerank_hybrid.jsonl` | Real `memory_rerank` hybrid (RRF of dense + BM25 → local Qwen3 cross-encoder) over fixed query/doc sets with known `expect_top1` ids. Docs are fed in a deliberately scrambled dense order (target never dense-first — validated by the loader). Pass = hybrid puts the target at top-1. A **BM25-only baseline** (the plugin's own `bm25_scores`) is computed per case and reported (scores, top-1, target rank) alongside the hybrid scores/ranks — it never gates the verdict. |

## Run

```powershell
$env:PYTHONPATH = 'src'
# all suites (default)
artifacts\venv\Scripts\python.exe scripts\eval\run_eval.py
# single suite(s)
artifacts\venv\Scripts\python.exe scripts\eval\run_eval.py --suite gguf --suite memory
artifacts\venv\Scripts\python.exe scripts\eval\run_eval.py --suite gguf,memory
artifacts\venv\Scripts\python.exe scripts\eval\run_eval.py --suite stt --suite rerank
```

Options: `--report PATH` (default `artifacts/eval-report.json`),
`--gguf-path PATH`, `--ollama-host URL`, `--ollama-model NAME`,
`--whisper-model NAME` (default `base`, local cache only),
`--golden-dir DIR`. Env override: `JARVIS_EVAL_GGUF_MODEL=path\to\model.gguf`.

Exit code is `0` iff every selected case passes, else `1`. Per-case
PASS/FAIL lines are printed and the full report (including evidence such as
the actual model JSON) is written to the report path.

## Notes

- **GGUF**: loads `models/jarvis/research/qwen3-1.7b-q4_k_m.gguf` (the
  configured `gguf-local` default; or `JARVIS_EVAL_GGUF_MODEL` /
  `--gguf-path`) once, then 4 short generations at temperature 0.
- **Plain prompts**: `run_plain_prompts.py --gguf-path PATH --label NAME
  --report PATH` probes the fixed backend's no-grammar chat path
  (temperature 0.6 / max_tokens 256) on factual/bullets/extraction prompts
  with deterministic cleanliness checks (see `artifacts/qwen3-swap-decision.md`
  for the qwen3-vs-qwen2.5 A/B that promoted qwen3 to `gguf-local`).
- **Ollama live cases**: start the server first (`ollama serve`). If the
  server is down the live cases fail honestly. If no model is pulled
  (`/api/tags` → `{"models": []}`), the `match_tags` live case asserts the
  backend honestly reports the model as not pulled rather than available.
- **Memory**: one `MemoryAPI` instance in a `TemporaryDirectory` (first init
  loads the local embedder, ~20 s); live data dirs are never touched.
- **STT**: fixtures live in `golden/audio/` (SAPI-synthesized; the fox phrase
  reuses `artifacts/sherpa_proof/sapi_phrase.wav`). If a fixture is deleted
  the harness re-creates it via PowerShell `System.Speech` on Windows.
  Moonshine (sherpa-onnx tiny int8) and faster-whisper `base` both load from
  local disk only. Per-case evidence includes the raw transcript, normalized
  tokens, WER edit breakdown (substitutions/deletions/insertions) and the
  exact-match flag.
- **Rerank**: the Qwen3-Reranker cross-encoder load dominates this suite
  (CPU scoring is slow, ~1 min per small query set on this machine); doc sets
  are kept at 4 short docs per query with `fusion_top_n: 3` (the fused
  top-3 sent to the cross-encoder; the BM25 baseline still covers all docs)
  to bound runtime. Evidence includes the
  hybrid scores, RRF/dense/BM25 ranks, the fused order, and the BM25-only
  baseline ranking/scores for comparison.
- Total runtime: under 6 minutes for all suites.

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

## Run

```powershell
$env:PYTHONPATH = 'src'
# all suites (default)
artifacts\venv\Scripts\python.exe scripts\eval\run_eval.py
# single suite(s)
artifacts\venv\Scripts\python.exe scripts\eval\run_eval.py --suite gguf --suite memory
artifacts\venv\Scripts\python.exe scripts\eval\run_eval.py --suite gguf,memory
```

Options: `--report PATH` (default `artifacts/eval-report.json`),
`--gguf-path PATH`, `--ollama-host URL`, `--ollama-model NAME`,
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
- Total runtime: well under 5 minutes.

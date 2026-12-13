# Phase 6 Report — Research + AVIS Verification

- **Date:** 2026-12-13
- **Status:** Complete (deep-research LLM loop deferred — see §5)
- **Plugins:** `plugins/research_avis/`, `plugins/research_papers/`
- **Shared utility:** `platform/text.py`
- **Tests:** `tests/unit/test_research_plugins.py` (17 tests) + gateway e2e (16 checks)

---

## 1. What was built

| Piece | Purpose |
|---|---|
| `research_avis/plugin.py` | AVIS tools: claim verification, MMD drift check, halt routing, full pipeline |
| `research_papers/plugin.py` | Local PDF/TXT/MD corpus index, TF-IDF-style search, stats |
| `platform/text.py` | Deterministic tokenizer, F1/Jaccard similarity, snippets, top terms |
| `gateway/routes.py` | `/api/research/{verify_claim,drift_check,halt_decision,avis_run}` and `/api/research/papers/{index,search,stats}` |

### Fixed: AVIS engine imports

The engine copied from `AGI/AVIS` used absolute `AVIS.core.*` imports that could
not resolve inside the package. They are now relative
(`from .e_process import ...`), so the original math runs unchanged:

- `engine/core/e_process.py` — e-process anytime-valid stopping
- `engine/core/mmd_detector.py` — linear-time MMD drift detection
- `engine/core/adaptive_cp.py` — adaptive conformal prediction
- `engine/core/audit.py` — ANSWER / FLAGGED / ABSTAIN / ESCALATE routing

### Tools exposed to agents

| Tool | Safety | Description |
|---|---|---|
| `research.verify_claim` | safe | Lexical support score for a claim against evidence passages |
| `research.drift_check` | safe | MMD² shift test between reference and test vectors |
| `research.halt_decision` | safe | AVIS audit decision from e-value + prediction set + drift |
| `research.avis_run` | safe | Full pipeline over candidate answers |
| `research.papers_index` | safe | Incremental corpus indexing (force optional) |
| `research.papers_search` | safe | Ranked search with snippets and matched terms |
| `research.papers_get` | safe | Metadata/snippet for one document id |
| `research.papers_stats` | safe | Corpus and index health |

Events published: `research.verification`, `research.avis_result`,
`research.papers_indexed`.

## 2. Truthfulness notes

- **Verifier is lexical.** `verify_claim` uses token F1 + Jaccard, not a hidden
  LLM judge. Output labels the verifier explicitly.
- **E-values are certified only when calibrated.** `avis_run` accepts
  `calibration_scores`; without them it uses `p_null = 0.5` and returns
  `calibrated: false` plus a "screening only" note. No fake guarantees.
- **PDF text extraction is optional.** `pypdf`/`PyPDF2` are used when present;
  otherwise PDFs are indexed by filename and marked `text_available: false`.
- **No silent success.** Empty corpus, missing evidence, malformed vectors and
  empty candidate lists all return explicit errors.

## 3. Verification

| Check | Result |
|---|---|
| AVIS engine self-test (`self_contained_test`) | Type-I error 0.015 ≤ 0.10 ✓; coverage 1.000 ≥ 0.90 ✓ |
| Full unit suite | **59 passed** |
| Gateway e2e | **16/16 passed** |
| Paper index round-trip | 2 docs indexed, persisted, reused on re-index |
| Drift detection | stable sample → no shift; mean-shifted sample → shift |

## 4. Configuration

```yaml
research_avis:
  alpha: 0.10

research_papers:
  corpus: data/corpus/research_papers
  index: data/storage/research_papers_index.json
```

Drop papers into `data/corpus/research_papers/`, then call
`research.papers_index` (or `POST /api/research/papers/index`).

## 5. Deferred

- **Deep-research LLM loop** (`skills/web_research_pipeline.py`) is not exposed
  as a tool yet: it needs an LLM agent handle, which the plugin context does not
  currently carry. Expose it in Phase 8 when the model router is attached to the
  context.
- **Web UI citation viewer** is part of the frontend track; the API already
  returns snippets, scores and source paths for it.

## 6. Next: Phase 7 — Security (Burp MCP)

1. Implement a real MCP **SSE** client in `platform/mcp_client.py`.
2. Connect to `http://127.0.0.1:9876/sse`, pull tool schemas as `burp_*`.
3. Enforce scope allowlist + approval gates; passive-only by default.
4. Redact cookies/tokens from logs; audit every request.

# JARVIS ONE

**One local-first AI platform built from eight separate projects** — chat, voice,
vision, research, desktop automation, and authorized security testing sharing
one brain, one memory, and one plugin system.

> **Status:** Phase 0 complete (repo baseline + audit). The unified kernel
> boots in Phase 1. See [`MASTER_PLAN.md`](MASTER_PLAN.md) for the full roadmap.

---

## Why this repo exists

The workspace grew into independent projects that could not talk to each other:

| Project | Role in JARVIS ONE |
|---|---|
| `personal_assistance/` (JARVIS) | **Kernel** — planner, memory, safety, local models, MCP |
| `apps/` | Plugins — legacy chat backends, YOLO vision, voice |
| `AGI/` | Research + AVIS verification plugin; React UI base; automation scripts |
| `burp_ai/` | Security plugin via MCP (opt-in, authorized labs only) |
| `tts/Spark-TTS/` | Voice-cloning TTS plugin (isolated Python 3.12 + CUDA service) |
| `src/utils/` | Shared platform helpers (RAG, storage, Windows glue) |

---

## Current phase

| Phase | Focus | State |
|---|---|---|
| **0** | Freeze, backup, baseline, dependency split | ✅ done |
| **1** | Kernel extraction + plugin SDK + headless boot | ⏳ next |
| 2 | Gateway (FastAPI) + web/CLI shell | planned |
| 3–9 | Memory, voice, vision, research, security, automation, release | planned |

Read:

- [`MASTER_PLAN.md`](MASTER_PLAN.md) — architecture, phases, timeline, risks
- [`docs/PHASE0_REPORT.md`](docs/PHASE0_REPORT.md) — what was done and found
- [`docs/BASELINE.md`](docs/BASELINE.md) — code + dependency audit
- [`docs/adr/ADR-001-unified-architecture.md`](docs/adr/ADR-001-unified-architecture.md) — design decision

---

## Environment

Use **Python 3.12**. The machine-wide Python 3.15 is not supported by PyTorch
and most of the stack.

```powershell
uv venv --python 3.12 artifacts\venv
uv pip install -r requirements\core.txt -r requirements\dev.txt `
  --python artifacts\venv\Scripts\python.exe
```

Optional feature sets: `requirements\voice.txt`, `requirements\vision.txt`,
`requirements\cloud.txt`. Spark-TTS uses its own environment
(`requirements\spark.txt`).

---

## Repository map (target)

```
jarvis/        unified kernel package (extracted from personal_assistance/src)
platform/      config, events, plugin SDK, gateway, storage, RAG, safety
plugins/       tts_kokoro, tts_spark, stt_whisper, vision_yolo,
               research_avis, research_papers, security_burp,
               automation_desktop, model_backends
ui/            web (React) + cli
requirements/  split dependency sets
docs/          plan, baseline, ADRs, runbooks
archive/       frozen scratch/bundles (git-ignored)
```

The folders above are created in Phase 1; today the original projects remain
in place and are documented as legacy.

---

## Baseline snapshot

- 221 Python files (~79k lines) across the projects, **0 syntax errors**
- **45 broken internal imports** and **30 silently-failed subsystems** —
  both fixed in Phase 1
- 73 third-party packages referenced; core set resolves on Python 3.12
- Heavy assets kept out of git: 11.5 GB models, 1.8 GB paper vault,
  bundled zips, private data

Run the audit again at any time:

```powershell
python scripts\baseline_audit.py
```

---

## Safety

- Local-first by default; cloud models are opt-in.
- Dangerous tools require explicit approval and are audited.
- The Burp security plugin is for systems you own or are explicitly authorized
  to test, passive-first, scope-limited, off by default.
- Camera and microphone are off unless explicitly started.

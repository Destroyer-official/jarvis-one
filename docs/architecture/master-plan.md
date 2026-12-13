# JARVIS ONE — Master Plan for Unifying All AI Projects

**Status:** Released v1.0.0
**Progress:** **Phases 0–9 complete** (2026-12-13). Latest: Phase 9 — unified `jarvis` CLI, validated backup/restore, Docker profiles, cross-platform dependency markers, release docs and a 1.0.0 wheel. Known gaps are listed in [`reports/phase-9.md`](reports/phase-9.md#7-honest-limitations-carried-into-10).
**Date:** 2026-12-12
**Goal:** Turn the 8 independent projects in `D:\code\Side_projects\ai` into **one installable, one-command, one-UI product** that shares one brain, one memory, one model layer, and one plugin system.

---

## 1. Executive Summary

Today you have excellent pieces that do not talk to each other:

- **JARVIS** (`personal_assistance/`) — the real brain: autonomous agent, ReAct planner, tiered memory, local-only LLM routing, safety, voice, MCP, 150+ modules.
- **Legacy chat apps** (`apps/`) — DialoGPT, Mistral, Phi, FastChat, enhanced assistant, YOLO webcam, XTTS demo.
- **AGI research lab** (`AGI/`) — AVIS verification math, React research UI, paper vault, retry/desktop automation.
- **Burp security pack** (`burp_ai/`) — MCP bridge to Burp Suite.
- **Spark-TTS** (`tts/`) — high-quality zero-shot voice cloning.
- **Shared utils** (`src/utils/`) — RAG, SQLite, LLaMA, Windows integration.

**The plan:** keep **JARVIS as the kernel** and convert every other project into a **plugin** behind a single **Plugin SDK + Event Bus + Gateway**. One process boots everything, one web/voice/CLI interface drives everything, and one memory store records everything.

The result is a single local-first AI platform: **chat + voice + vision + research + computer-use + security testing**, running on your machine, with optional cloud models.

---

## 2. Current Inventory (verified)

| Project | Size | What it really is | Role in final product |
|---|---:|---|---|
| `personal_assistance/` | ~14.5 GB | JARVIS autonomous agent (Letta memory, ReAct, capability forge, local GGUF/Ollama, MCP, voice, safety) | **Kernel / brain** |
| `apps/` | ~0.2 MB | 7 legacy standalone demos (chatbots, YOLO webcam, voice) | **Plugins** (model backends, vision, voice) |
| `AGI/` | ~1.8 GB | AVIS verification math, React research UI, paper vault, retry automation | **Research + verification plugin** and **web UI base** |
| `burp_ai/` | ~22 MB | MCP bridge/config pack for Burp Suite | **Security plugin** (MCP) |
| `tts/Spark-TTS/` | ~7 MB | LLM-based TTS, zero-shot cloning (PyTorch 2.5+, Python 3.12) | **TTS provider plugin** |
| `src/utils/` | <1 MB | RAG (FAISS), SQLite helpers, LLaMA helpers, Windows integration | **Shared library** |
| `data/` | ~40 MB | Conversations + training data | **Knowledge/data migration** |
| `database/` | ~0 MB | `assistant.db`, `init_db.sql` | **Legacy DB migration** |
| `sandbox/`, `New folder (2)/` | ~0 MB | Scratch scripts | **Archive** |

### Known issues to fix first (found in code)

1. `personal_assistance/main.py` imports `src.core.autonomous_evolution_activator`, which **does not exist** — boot prints a warning and continues.
2. `FinalSystemIntegration` imports ~30 modules that were archived; most resolve to `None` (silent `except ImportError: pass`). Integration status is therefore misleading.
3. `src/core/config.py` still lists cloud providers (`groq`, `openai`, `anthropic`, `gemini`) while `provider_registry.py` is **local-only v3**. Config and code disagree.
4. `src/tools/mcp_tool_client.py` is a **stub** (stdio only, mock schemas). It cannot yet talk to Burp's SSE endpoint.
5. README says `python src/main.py`, but the real entry point is `python main.py`.
6. Three separate model/TTS/voice approaches exist (`kokoro-onnx`, XTTS demo, Spark-TTS) with no common interface.
7. ~14.5 GB includes `.venv`, model weights, and 5 `JARVIS_Bundle_*.zip` files that must **never** enter git.

> These are fixable in Phase 0–1 and are prerequisites for a reliable unified boot.

---

## 3. Product Definition — What "All Work Together" Means

A user should be able to:

1. **Boot once:** `python -m jarvis` (or `jarvis up`) starts core + gateway + plugins.
2. **Talk or type:** same session via CLI, web UI, or wake-word voice.
3. **Use every capability from one place:**
   - "Summarize this PDF" → document/RAG plugin
   - "What do you see?" → YOLO vision plugin
   - "Say it in my cloned voice" → Spark-TTS plugin
   - "Research halting methods and verify with AVIS" → research plugin + AVIS
   - "Check this staging app for IDOR" → Burp security plugin (with approval gates)
   - "Click Retry on that dialog" → desktop automation plugin
4. **Share memory:** every plugin reads/writes the same tiered memory (working, episodic, semantic, graph).
5. **Share models:** one provider registry (local GGUF/Ollama by default, optional cloud).
6. **Stay safe:** one policy engine classifies every tool call as `safe / caution / dangerous`; dangerous actions require approval.

**Non-goals for v1:** training new foundation models, cloud SaaS multi-tenancy, mobile app, replacing Burp itself.

---

## 4. Target Architecture

```
┌──────────────────────────────────────────────────────────────────────────────┐
│                            INTERFACES (one session)                          │
│   CLI (rich)      Web UI (React + FastAPI)      Voice (wake→STT→TTS)   MCP    │
└───────────────────────────────────┬──────────────────────────────────────────┘
                                    │  WebSocket / REST / SSE / stdio
┌───────────────────────────────────▼──────────────────────────────────────────┐
│                         GATEWAY  (FastAPI + Event Bus)                       │
│   auth/session · streaming · plugin registry · health · audit log            │
└───────────────────────────────────┬──────────────────────────────────────────┘
                                    │
┌───────────────────────────────────▼──────────────────────────────────────────┐
│                      ORCHESTRATION (JARVIS kernel, existing)                 │
│   JarvisOrchestrator · ReAct planner · task router · agent mesh · scheduler  │
│   capability gap detector · self-forge · verifier · reflection               │
└───────┬───────────────┬───────────────┬───────────────┬──────────────────────┘
        │               │               │               │
┌───────▼──────┐ ┌──────▼───────┐ ┌─────▼──────┐ ┌──────▼─────────┐
│  CAPABILITY  │ │   MEMORY     │ │   MODEL    │ │    SAFETY      │
│   PLUGINS    │ │              │ │   LAYER    │ │                │
│ chat         │ │ working      │ │ GGUF       │ │ policy engine  │
│ vision       │ │ episodic     │ │ Ollama     │ │ sandbox        │
│ voice/TTS    │ │ semantic     │ │ cloud(opt) │ │ approval queue │
│ research     │ │ graph        │ │ embeddings │ │ audit trail    │
│ security     │ │ profile      │ │ STT/TTS/VLM│ │ secrets vault  │
│ automation   │ │              │ │            │ │                │
└──────────────┘ └──────────────┘ └────────────┘ └────────────────┘
        │
┌───────▼──────────────────────────────────────────────────────────────────────┐
│                     PLATFORM (shared library)                                │
│  config · events · logging · telemetry · plugin SDK · storage · Windows glue │
└──────────────────────────────────────────────────────────────────────────────┘
```

### Design rules

- **Kernel stays Python.** Reuse `personal_assistance/src`; do not rewrite what works.
- **Everything else is a plugin.** No plugin imports another plugin directly; they communicate via the Event Bus.
- **Adapters, not copies.** Wrap existing code; move files only after the adapter passes tests.
- **Local-first, cloud-optional.** Default provider chain: `GGUF → Ollama`; cloud only if a key is configured.
- **One config file.** `config/jarvis.yaml` with env-var overrides; delete duplicate JSON configs after migration.
- **One memory API.** Plugins call `memory.remember()` / `memory.recall()`; they never touch SQLite/Chroma directly.

---

## 5. Integration Mapping

| Source | Convert to | Method | Phase |
|---|---|---|---|
| `personal_assistance/src/core`, `agents`, `memory`, `safety`, `skills` | `core/` (kernel) | Move package, keep imports working via `jarvis` package shim | P1 |
| `personal_assistance/src/ui/voice_agent.py` (Kokoro) | `plugins/tts_kokoro` | Adapter implementing `TTSProvider` | P1 |
| `personal_assistance/src/ui/hearing_agent.py`, `wake_word_engine.py` | `plugins/stt_whisper` | Adapter implementing `STTProvider` | P4 |
| `apps/webcam_object_detection/*` | `plugins/vision_yolo` | Wrap in `VisionPlugin`, emit `vision.detection` events | P5 |
| `tts/Spark-TTS` | `plugins/tts_spark` | HTTP microservice (separate venv, Python 3.12 + CUDA); adapter calls it | P4 |
| `apps/*` chatbots (DialogGPT, Mistral, Phi, FastChat) | `plugins/model_backends` | Register as `ChatBackend` providers in provider registry | P8 |
| `apps/enhanced_assistant` (JARVIS persona + SQLite) | `plugins/persona_legacy` | Import memory/config, then retire | P8 |
| `AGI/AVIS` | `plugins/research_avis` | Expose `verify_claim`, `drift_check`, `halt_decision` tools | P6 |
| `AGI/Research_Papers` + `agi-research-ui` | `plugins/research_papers` + `ui/web` | Index PDFs into Chroma; rebuild UI as gateway frontend | P6 |
| `AGI/retry_automation` | `plugins/automation_desktop` | Wrap screen/click logic as `caution/dangerous` tools | P8 |
| `burp_ai` + `Custom-AI-Agent-full-1.0.0.jar` | `plugins/security_burp` | Real MCP **SSE** client; tool names prefixed `burp_*` | P7 |
| `src/utils/rag_utils.py` | `platform/rag.py` | Canonical RAG (sentence-transformers + FAISS/Chroma) | P1 |
| `src/utils/app_utils.py` | `platform/storage.py` | Canonical SQLite helpers; migrate `assistant.db` | P1 |
| `src/utils/windows_integration.py` | `platform/windows.py` | Used by automation + desktop plugins | P1 |
| `scripts/` | `tools/` | Keep as dev utilities | P9 |
| `sandbox/`, `New folder (2)/`, bundles, backups | `archive/` (git-ignored) | Move, don't delete | P0 |

---

## 6. Plugin SDK Contract

Every plugin implements the same interface and is discovered automatically.

```python
# platform/plugin.py
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

@dataclass
class PluginContext:
    config: dict
    memory: "MemoryAPI"
    models: "ModelRouter"
    events: "EventBus"
    safety: "SafetyAPI"
    logger: "Logger"

@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict          # JSON Schema (same shape as MCP)
    handler: callable
    safety: str = "safe"      # safe | caution | dangerous
    category: str = "general"

class JarvisPlugin(ABC):
    name: str = "unnamed"
    version: str = "0.0.0"
    capabilities: list[str] = field(default_factory=list)

    @abstractmethod
    async def setup(self, ctx: PluginContext) -> None: ...

    @abstractmethod
    def tools(self) -> list[ToolSpec]: ...

    async def teardown(self) -> None:
        """Optional cleanup."""

    async def handle_event(self, event: "Event") -> None:
        """Optional: react to bus events."""
```

**Lifecycle:** `discover → setup → register tools/events → run → teardown`.
Tools are bridged into the existing `ToolRegistry` and exposed over MCP, so JARVIS's ReAct loop can call them with zero changes.

### Event Bus (in-process, async)

```python
await events.publish("vision.detection", {"objects": [...], "source": "webcam"})
await events.publish("voice.transcript", {"text": "check the server", "confidence": 0.94})
await events.publish("security.issue", {"severity": "high", "endpoint": "/api/orders/42"})
```

Rules: events are typed, immutable, timestamped, and logged. Plugins subscribe with `events.subscribe("vision.*", handler)`.

---

## 7. Unified API Surface

**REST**
- `POST /api/chat` — `{session_id, message, stream}` → SSE/JSON
- `POST /api/voice` — audio in → transcript + audio out
- `POST /api/vision` — image/frame → detections
- `GET  /api/status` — kernel + plugin + model health
- `GET  /api/plugins` — registry + capabilities + safety levels
- `POST /api/memory/search` — semantic recall
- `GET  /api/audit` — tool-call history
- `POST /api/approvals/{id}` — approve/deny dangerous tool

**WebSocket** `/ws` — one session, streams tokens, events, and UI updates.

**MCP** `/mcp` — expose JARVIS tools to external agents (OpenCode, Claude Code, etc.).

---

## 8. Repository Layout (target)

```
ai/
├── jarvis/                      # installable package
│   ├── core/                    # from personal_assistance/src/core
│   ├── agents/                  # from src/agents
│   ├── memory/                  # from src/memory
│   ├── safety/                  # from src/safety
│   ├── skills/                  # from src/skills
│   ├── tools/                   # from src/tools
│   └── __main__.py              # `python -m jarvis`
├── platform/
│   ├── config.py   events.py   plugin.py   registry.py
│   ├── gateway.py  storage.py  rag.py      windows.py
│   └── security.py
├── plugins/
│   ├── tts_kokoro/     tts_spark/      stt_whisper/
│   ├── vision_yolo/    research_avis/  research_papers/
│   ├── security_burp/  automation_desktop/  model_backends/
├── ui/
│   ├── web/                     # React (seeded from agi-research-ui)
│   └── cli/                     # rich terminal
├── config/
│   ├── jarvis.yaml              # single source of truth
│   ├── plugins.yaml
│   └── mcp_servers.yaml
├── data/                        # git-ignored heavy data
├── models/                      # git-ignored weights
├── artifacts/                   # .venv, bundles, backups (git-ignored)
├── tests/                       # unit + integration + smoke
├── deploy/                      # Docker, compose profiles, scripts
├── docs/                        # architecture, ADRs, runbooks
├── archive/                     # frozen old code, read-only
├── pyproject.toml               # uv/hatch workspace
├── uv.lock
└── MASTER_PLAN.md               # this file
```

**Windows note:** do not move the 14 GB model folders. Create junctions:
`mklink /J models\jarvis D:\...\personal_assistance\my_jarvis_models`
and point `config/jarvis.yaml` at `models/`.

---

## 9. Phased Roadmap

Estimates assume **one developer, part-time (~20 h/week)**. Each phase ends with a demo and acceptance criteria.

### Phase 0 — Freeze, Backup, Baseline (2–3 days)

**Tasks**
1. Create `archive/` and move bundles, `sandbox/`, `New folder (2)/`, old backups there (git-ignored).
2. `git init` at root; add `.gitignore` for `.venv`, `models/`, `artifacts/`, `archive/`, `*.zip`, `__pycache__`.
3. Record baseline: run `python -c "import jarvis"` from `personal_assistance`; capture failing imports.
4. Pin dependencies with `uv` (split: `core`, `voice`, `vision`, `spark`, `dev`).
5. Write `docs/ADR-001-unified-architecture.md`.

**Accept:** clean repo, reproducible install, baseline report of what currently boots.
**Risk:** moving files breaks relative imports → move, then re-test.

---

### Phase 1 — Kernel + Platform + Plugin SDK (1.5 weeks)

**Tasks**
1. Create `jarvis/` package; move `personal_assistance/src/*` into it with a compatibility shim (`sys.modules["src"] = jarvis` during transition).
2. Fix boot: remove/replace missing `autonomous_evolution_activator`; make `FinalSystemIntegration` log **which** modules loaded vs. skipped (no silent pass).
3. Reconcile config: delete stale cloud entries or gate them behind `providers.cloud.enabled: false`.
4. Build `platform/plugin.py`, `platform/events.py`, `platform/registry.py`.
5. Bridge plugin `ToolSpec` → existing `ToolRegistry` (category + safety preserved).
6. Unify RAG/storage/windows helpers into `platform/`.
7. Add `python -m jarvis` entry that boots kernel + registry with **no plugins**.

**Accept**
- `python -m jarvis` boots in <10 s with a clear status table.
- `pytest -q` runs existing tests; failures documented, no new ones.
- One demo plugin (`echo`) registers a tool and is callable from the ReAct loop.

**Deliverable:** `jarvis-one` v0.1 — headless kernel with plugins.

---

### Phase 2 — Gateway + Unified UI Shell (1 week)

**Tasks**
1. FastAPI app with `/api/chat`, `/api/status`, `/api/plugins`, `/ws`.
2. Streaming responses (SSE + WebSocket) from the existing LLM handler.
3. CLI: `jarvis chat`, `jarvis status`, `jarvis plugins`.
4. Seed `ui/web` from `AGI/agi-research-ui` (Vite/React/Tailwind), add Chat + Status + Plugins pages.
5. Structured audit log (JSONL) for every tool call.

**Accept:** chat from browser, CLI, and `curl` hits the same session and memory.
**Deliverable:** `jarvis-one` v0.2 — one UI.

---

### Phase 3 — Memory Unification (3–4 days)

**Tasks**
1. Define `MemoryAPI`: `remember`, `recall`, `forget`, `consolidate`, `profile`.
2. Map working → RAM, episodic → SQLite (`episodic_store`), semantic → Chroma (`semantic_store`), graph → Neo4j (`knowledge_graph`).
3. Migrate `database/assistant.db` + `data/*.json(l)` into episodic/semantic stores.
4. Add migration script + rollback.

**Accept:** a fact told in the web UI is recalled from the CLI after restart.
**Deliverable:** cross-interface persistent memory.

---

### Phase 4 — Voice Stack (1.5–2 weeks)

**Tasks**
1. `TTSProvider` interface; wrap Kokoro (`plugins/tts_kokoro`).
2. Run Spark-TTS as an isolated HTTP service (`plugins/tts_spark`, Python 3.12 + CUDA venv, port 8101); adapter implements `TTSProvider` with voice cloning.
3. `STTProvider`; wrap `faster-whisper`; wire `openwakeword` + Silero VAD.
4. Full loop: wake word → STT → kernel → streaming TTS.
5. Barge-in (stop speaking when user talks) and per-sentence streaming.

**Accept:** hands-free conversation for 2 minutes; Spark clone of a 10 s reference clip works; graceful fallback to Kokoro when GPU unavailable.
**Deliverable:** voice mode v1.

---

### Phase 5 — Vision (4–5 days)

**Tasks**
1. `VisionPlugin` wrapping `apps/webcam_object_detection/webcam_yolov8n.py`.
2. Camera lifecycle (start/stop, device index), FPS guard, graceful no-camera mode.
3. Emit `vision.detection` events; add `vision.describe` tool for the agent.
4. Web UI camera panel with bounding boxes.

**Accept:** "What do you see?" returns detections; camera failure does not crash the kernel.
**Deliverable:** multimodal perception.

---

### Phase 6 — Research + Verification (1–1.5 weeks)

**Tasks**
1. Wrap `AGI/AVIS` as `plugins/research_avis` exposing `verify_claim`, `drift_check`, `halt_decision`.
2. Index `AGI/Research_Papers` PDFs into Chroma with metadata (year, venue, tags).
3. `deep research` pipeline: plan → retrieve → read → synthesize → cite (reuse existing `web_research_pipeline`).
4. Add citation viewer to web UI (reuse AGI's KaTeX renderer).

**Accept:** a research query returns a cited brief; AVIS returns deterministic pass/fail with numbers.
**Deliverable:** research agent with verifiable outputs.

---

### Phase 7 — Security Plugin (Burp) (1 week)

**Tasks**
1. Implement real **MCP SSE** support in `platform/mcp_client.py` (replace the stub).
2. Connect to `http://127.0.0.1:9876/sse`; pull tool schemas; prefix `burp_*`.
3. Enforce scope file + explicit approval for every `[unsafe]` tool; default passive-only.
4. Redaction: strip cookies/tokens before logging; audit every request.
5. Web UI: findings table with severity/confidence/evidence + report export (Markdown).

**Accept:** passive scan of an authorized lab target produces a report; unsafe tools cannot run without approval; out-of-scope hosts blocked.
**Deliverable:** authorized-testing agent.

> Safety: only test systems you own or have written permission to test. Keep Unsafe Mode off by default.

---

### Phase 8 — Legacy Apps + Computer-Use (1 week)

**Tasks**
1. Register DialogGPT / Mistral / Phi / FastChat as `ChatBackend` providers (lazy-loaded, optional).
2. Wrap `AGI/retry_automation` + `desktop_control` as `automation_desktop` tools (`caution`/`dangerous`).
3. Add screenshot → act loop with a hard step limit and kill switch.
4. Retire duplicated configs/DBs; archive originals.

**Accept:** "open Notepad and type X" works with approval; legacy chat backend selectable in UI.
**Deliverable:** full capability parity.

---

### Phase 9 — Hardening, Packaging, Release (1 week)

**Tasks**
1. Tests: unit (per plugin), integration (kernel↔gateway), smoke (boot + chat + voice stub + vision stub).
2. Docker Compose profiles: `core`, `voice`, `vision`, `research`, `security` (GPU optional).
3. `jarvis doctor` — checks Python, CUDA, Ollama, ports, models, permissions.
4. Docs: quick start, plugin authoring, security policy, troubleshooting.
5. Release `v1.0.0` with changelog and backup/restore script.

**Accept:** fresh machine → `jarvis doctor` → `jarvis up` → chat in under 15 minutes (excluding model downloads).
**Deliverable:** JARVIS ONE v1.0.

---

## 10. Timeline

| Week | Phase | Milestone |
|---:|---|---|
| 1 | P0 + start P1 | Clean repo, baseline, package skeleton |
| 2 | P1 | Kernel boots with plugin SDK |
| 3 | P2 | Web + CLI + API live |
| 4 | P3 | Unified memory |
| 5–6 | P4 | Voice loop + Spark-TTS |
| 7 | P5 | Vision |
| 8–9 | P6 | Research + AVIS |
| 10 | P7 | Burp security plugin |
| 11 | P8 | Legacy apps + automation |
| 12 | P9 | Tests, Docker, docs, v1.0 |

Buffer: +2 weeks for dependency/GPU issues (realistic total **~14 weeks part-time**).

---

## 11. Risks & Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| 14.5 GB models/venv get into git | Repo unusable | `.gitignore` + `artifacts/`, junctions for models |
| Dependency conflicts (torch 2.5, Python 3.12 vs 3.10) | Install fails | Isolate Spark-TTS in its own service/venv; pin per-extra deps |
| Dead/archived modules in kernel | False "integrated" status | Replace silent `except ImportError` with explicit capability report |
| Windows-only APIs (`pywinauto`, `pywin32`) | Portability | Keep behind `platform/windows.py`; degrade gracefully |
| Burp unsafe tools misuse | Legal/safety | Scope allowlist, approval queue, passive default, audit log |
| Local model quality/speed | Poor UX | Model router tiers + Ollama fallback + streaming |
| Self-modification code forge | Instability | Sandbox + verifier + checkpoint/rollback already present; require approval |
| Camera/mic privacy | Trust | Explicit start/stop, indicator, no background capture by default |
| Two configs disagree (`config.py` vs registry) | Wrong provider | Single `jarvis.yaml`; delete stale config in P1 |
| Moving code breaks imports | Boot failures | Compatibility shim + move in small commits + tests |

---

## 12. Security & Safety Rules (non-negotiable)

1. **One policy engine.** Every tool call passes `safety.check(tool, args)`.
2. **Default deny for dangerous actions.** Shell, file delete, registry, network scans, security payloads require explicit approval.
3. **Scope allowlist** for security testing; never scan public hosts by default.
4. **Secrets** only from env/vault; never logged; redact cookies/tokens/keys.
5. **Sandbox** all generated/forged code; no direct host execution without verification.
6. **Audit everything** to append-only JSONL with timestamps and hashes.
7. **Kill switch** for autonomous mode and desktop automation.
8. **Privacy:** camera/mic off by default; explicit user start; visible indicator.

---

## 13. Decisions Needed From You

1. **Primary interface:** web UI first, or voice first? (Plan assumes web + CLI first, voice by week 6.)
2. **Model policy:** strict local-only (current v3 direction), or cloud optional? (Plan: local default, cloud opt-in.)
3. **Spark-TTS:** is a CUDA GPU available? If not, ship Kokoro only and make Spark optional.
4. **Burp:** is this for your own labs only? (Determines whether the security plugin ships enabled or opt-in.)
5. **Repo strategy:** new `jarvis/` package at root (recommended) vs. renaming `personal_assistance` in place?
6. **Naming:** keep "JARVIS ONE", or prefer another product name?

---

## 14. Immediate Next 10 Actions

1. Back up `personal_assistance` (zip outside the repo).
2. `git init` at root + `.gitignore` + `archive/` move.
3. Write `pyproject.toml` (uv workspace) and lock base deps.
4. Fix `main.py` / `final_integration.py` boot to report real module status.
5. Create `jarvis/__main__.py` that boots kernel headless.
6. Implement `platform/plugin.py` + `platform/events.py` + `platform/registry.py`.
7. Build the `echo` demo plugin and call it through the ReAct loop.
8. Add FastAPI gateway with `/api/status` + `/ws`.
9. Seed `ui/web` from `agi-research-ui` and connect chat.
10. Wrap YOLO as the first real plugin (smallest visible win).

---

## 15. Definition of Done (v1.0)

- [x] One command boots kernel, gateway, and enabled plugins.
- [x] CLI, web, and voice share one kernel and one memory store.
- [x] All 8 projects are reachable as plugins or archived with a documented reason.
- [ ] Local GGUF + Ollama work; cloud is optional and off by default.
  *Ollama adapter verified offline-honest; local GGUF requires `llama-cpp-python` + weights, not exercised.*
- [x] Dangerous actions require approval; audit log is complete.
- [x] `jarvis doctor` validates a fresh install.
- [ ] Tests: ≥80% coverage on `platform/` and each plugin's adapter; smoke test green.
  *125 tests and the smoke test are green; coverage was not measured.*
- [x] Docs: quick start, plugin authoring, security policy, troubleshooting.
- [x] `v1.0.0` tagged; backup/restore verified.

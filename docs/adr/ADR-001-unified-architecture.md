# ADR-001 — Unify the projects as a JARVIS kernel + plugin mesh

- **Status:** Accepted (Phase 0)
- **Date:** 2026-12-12
- **Deciders:** Project owner
- **Supersedes:** none

## Context

The repository contains eight independently built AI projects:

| Project | Stack | State |
|---|---|---|
| `personal_assistance` (JARVIS) | Python 3.10, 63k LOC, local GGUF/Ollama, Chroma/SQLite/Neo4j | Most complete, but dirty and partially broken |
| `apps/` | Python, Transformers/llama-cpp/YOLO | Demo scripts, no shared interface |
| `AGI/` | Python (NumPy/SciPy) + React/Vite | Research engine + UI + automation scripts |
| `burp_ai` | Java extension + MCP bridge + Node | Config pack, no Python integration |
| `tts/Spark-TTS` | PyTorch 2.5.1, Python 3.12, CUDA | Upstream repo, isolated dependencies |
| `src/utils/` | Python | Shared helpers used by `apps/` |
| `data/`, `database/` | JSONL/SQLite | Private conversation/training data |
| `sandbox/`, `New folder (2)/` | Scratch | Disposable |

They share no interfaces. Each has its own config, entry point, memory, and
model loading. Bootstrapping more than one at a time is manual, and results are
not composable.

## Decision

1. **JARVIS is the kernel.** `personal_assistance/src` becomes the `jarvis/`
   package. We reuse its orchestrator, ReAct loop, memory, safety, tool
   registry, and provider registry rather than rewriting them.
2. **Everything else becomes a plugin.** A single `JarvisPlugin` contract
   (`setup`, `tools`, `handle_event`, `teardown`) wraps legacy projects.
   Plugins never import each other directly.
3. **One async event bus.** Perception and capability results travel as typed
   events (`vision.detection`, `voice.transcript`, `security.issue`, …).
4. **One gateway, three interfaces.** FastAPI exposes REST + WebSocket + SSE;
   the React UI, CLI, and voice loop all attach to the same session.
5. **One memory API.** `remember / recall / forget / consolidate` maps to
   working (RAM), episodic (SQLite), semantic (Chroma), and graph (Neo4j).
6. **Local-first models.** Default chain is GGUF → Ollama. Cloud providers are
   optional, off by default, and configured in one place.
7. **One safety policy engine.** Every tool declares `safe | caution |
   dangerous`; dangerous calls need explicit approval; everything is audited.
8. **Monorepo, but not a big-bang move.** Phase 0 initializes the root repo and
   freezes heavy artifacts. Phase 1 extracts the kernel and SDK. Legacy code is
   archived only after its adapter passes tests.
9. **Heavy artifacts stay out of git.** Models (~11.5 GB), environments,
   bundles, the 1.8 GB paper vault, and private data are ignored. Windows
   junctions will expose models under `models/` without copying.

## Repository strategy for nested upstream repos

`personal_assistance/` and `tts/Spark-TTS/` are real git repositories with
upstream remotes and history. Phase 0 therefore **does not** rename or delete
their `.git` directories, and the root repo ignores those folders.

- History remains intact in the originals.
- Phase 1 copies/absorbs the **source** into `jarvis/` and `plugins/`, at which
  point the originals become read-only `legacy/` references.
- This avoids double-tracking ~14.5 GB and avoids destroying upstream history.

## Consequences

### Positive

- One boot, one session, one memory, one model layer.
- Capabilities ship independently and fail independently.
- Legacy demos become reusable instead of dead code.
- Local-first privacy and a single audit trail.
- Clear migration path with rollback (originals remain on disk).

### Negative / costs

- The kernel must be repaired first (45 broken internal imports, 30 silent
  integration failures).
- Plugin boundaries add indirection and require discipline.
- Spark-TTS needs a separate environment and service.
- Windows-specific code (`pywinauto`, `pywin32`) needs isolation behind
  `platform/windows.py`.

## Alternatives considered

1. **Big-bang merge into one script.** Fast to start, impossible to maintain;
   rejected.
2. **Keep projects separate, orchestrate with shell scripts.** No shared memory
   or safety; rejected.
3. **Full microservices for every capability.** Operationally heavy for a
   single-user local platform; rejected (plugins are in-process, except
   Spark-TTS which needs an isolated runtime).
4. **Rewrite from scratch.** Discards 63k LOC of working agent code; rejected.

## Follow-up decisions

- Primary interface order: web + CLI first, voice by Phase 4.
- Confirm GPU availability for Spark-TTS.
- Confirm security plugin is limited to authorized labs.
- Choose product name (working name: **JARVIS ONE**).

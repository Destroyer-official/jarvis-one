# Phase 9 Report — Hardening, Packaging, Release

- **Date:** 2026-12-13
- **Status:** Complete — JARVIS ONE `v1.0.0`
- **Scope:** CLI, backup/restore, Docker profiles, dependency portability,
  documentation, release validation
- **Tests:** full suite **125 passed** (16 new), gateway e2e **24/24**,
  `jarvis smoke` green

---

## 1. CLI

`src/jarvis_one/cli/main.py` is the single `jarvis` entry point.

| Command | Behaviour |
|---|---|
| `jarvis doctor` | Required + optional environment checks, `--json` output |
| `jarvis up` | Starts the FastAPI gateway (`--host`, `--port`, `--reload`) |
| `jarvis chat` | Interactive terminal shell |
| `jarvis status` | Kernel integration report |
| `jarvis smoke` | Doctor + kernel boot + plugin discovery + route table |
| `jarvis backup` | ZIP of `configs/` + `data/` (`--include-models`, `--no-corpus`) |
| `jarvis restore` | Validated restore (`--dry-run`, `--force`, `--yes`) |
| `jarvis --version` | `JARVIS ONE 1.0.0` |

`doctor` now separates required failures from optional profile failures. A
missing `kokoro`, Ollama service or CUDA device does not block boot; the
matching plugin reports why it is unavailable.

## 2. Backup and restore

`platform/backup.py` writes a ZIP with a manifest and includes:

| Included | Excluded |
|---|---|
| `configs/` | `logs/`, `screenshots/`, caches, `*.tmp`, `*.log` |
| `data/` (optionally excluding `corpus/`) | `models/` unless `include_models=True` |
| `models/` (opt-in) | paths outside `configs/`, `data/`, `models/` |

Restore validates every member (path traversal, absolute paths, unexpected
prefixes), checks conflicts before writing, supports a dry run, and extracts
through a temporary directory. `--force` is required to overwrite.

## 3. Packaging and portability

- `pyproject.toml` is `1.0.0`; console scripts point at real `main()` functions.
- `jarvis_one.__version__` is the single source of truth.
- Windows-only packages (`pywin32`, `pywinauto`, `comtypes`) now carry
  `sys_platform == "win32"` markers so `requirements/core.txt` installs on
  Linux containers.
- `uv build` produced `jarvis_one-1.0.0.tar.gz` and
  `jarvis_one-1.0.0-py3-none-any.whl`.
- The wheel was installed into a clean Python 3.12 venv with `--no-deps` and
  `jarvis --version` printed `JARVIS ONE 1.0.0`.

## 4. Docker

`docker/Dockerfile` and `docker-compose.yml` provide profiles:

| Profile | Port | Extras |
|---|---:|---|
| `core` | 8000 | core |
| `voice` | 8001 | `requirements/voice.txt` |
| `vision` | 8002 | `requirements/vision.txt` |
| `research` | 8003 | core |
| `security` | 8004 | core (MCP) |

State lives in named volumes; configs are mounted read-only. Desktop
automation is host-only and intentionally not containerised.

**Not validated:** Docker Desktop is not installed on this machine, so the
image was neither built nor run. Treat the first `docker compose build` as a
validation step; the report does not claim a working container.

## 5. Documentation

Added or rewrote:

| Document | Purpose |
|---|---|
| `README.md` | Product overview, capabilities, quick start, repo map, tests |
| `CHANGELOG.md` | 1.0.0 feature list and known limitations |
| `docs/quickstart.md` | Install, verify, run, enable features, backup |
| `docs/plugin-authoring.md` | Plugin contract, safety rules, config, tests |
| `docs/security-policy.md` | Safety levels, automation, Burp, secrets, logs |
| `docs/troubleshooting.md` | Installation, models, ports, platform issues |
| `docker/README.md` | Profiles, state, host-only automation, validation note |
| `docs/README.md` | Index updated |

## 6. Verification

| Check | Result |
|---|---|
| Unit + integration suite | **125 passed** |
| New tests | 12 backup/restore + 4 CLI |
| Gateway e2e | **24/24 passed** |
| `jarvis smoke` | doctor 0 required failures; 14/14 modules; 11 plugins; 42 routes |
| `jarvis doctor` | required checks pass; optional: `kokoro` missing, Ollama offline, CUDA unavailable |
| Backup | 17,407 files, 180.53 MiB (corpus excluded) |
| Restore dry run | 17,407 members validated, 17,407 conflicts reported |
| Wheel install | clean venv, `jarvis --version` = 1.0.0 |
| Docker | not run (Docker Desktop absent) |

## 7. Honest limitations carried into 1.0

1. **Desktop automation ships in safe mode.** Real input requires
   `safe_mode: false` and an approved `automation.arm`. The Notepad launch is
   covered by unit tests with a fake controller plus a read-only probe of the
   real controller, not an automated real keypress test.
2. **No real Burp instance was available.** The MCP SSE client is verified
   against a synthetic server; Burp remains disabled/passive by default.
3. **The UI backend selector is API-only.** `/api/models/*` supports choosing a
   backend; the React UI does not yet expose a picker.
4. **Legacy model weights are not bundled.** The backends report unavailable
   until a local path is configured.
5. **The kernel router is not attached to `PluginContext.models`.** The adapter
   exists and reports the gap.
6. **Coverage was not measured.** The suite is green, but the ≥80% target is
   unverified.
7. **Local GGUF was not exercised** because `llama-cpp-python` needs a Windows
   C++ toolchain and is intentionally excluded from core.
8. **Docker images are unbuilt** (see section 4).

## 8. Post-1.0 backlog

1. Add the UI backend picker and automation controls.
2. Validate the Compose profiles on a machine with Docker Desktop.
3. Add real Burp and real keypress acceptance tests behind explicit opt-in.
4. Measure coverage and raise it where the release target requires.

## 9. Post-1.0 follow-up (unreleased)

Closed the two highest-value items from the backlog:

1. **Kernel router attached.** `platform/model_router.py` is created in the
   gateway lifespan and passed as `PluginContext.models`. `POST /api/chat` and
   `/api/chat/stream` now generate through it, expose backend/model/availability
   metadata, and return an honest degraded answer when every backend is offline.
   `models.*` reuses the router registry.
2. **Deep research exposed.** `plugins/research_deep` runs the existing
   `WebResearchPipeline` in a worker thread through `router.chat_silent`. It is
   disabled by default, requires `approved=true`, caps depth at 3 and enforces a
   timeout.
3. **Memory embeddings are local-only.** `MemoryAPI`, `UnifiedMemory` and
   `EpisodicStore` load `models/jarvis/memory_embedder`; a Hugging Face download
   now requires `memory.allow_model_download: true`. Episodic/archival recall is
   session-filtered, and `forget` deletes the vector copy as well as the SQLite
   row.

Verification: 152 tests, e2e 27/27, smoke 12 plugins / 44 routes
(including `/api/research/deep`). Remaining gaps are the UI selector, real
Burp/desktop acceptance, coverage measurement and unbuilt Docker images.

# AGENTS.md — Guide for Codex Cloud & AI Coding Agents

## Core Mission & Product Philosophy (Read First)
JARVIS ONE is built to be a **real, self-evolving, autonomous JARVIS** controlling the user's PC and digital workflows using collaborating small local SLMs — **never a hardcoded bot, never mocked/simulated actions in runtime execution**:
- **Real Autonomous Worklists (Not Hardcoded Commands):** Plain user goals (even complex multi-step desktop, OS, PowerShell/Python, file, web, WhatsApp, and vision jobs) are planned dynamically by `WorklistOrchestrator` (`orchestrator.py`), repaired on failure (`_try_repair_step`), and adapted across rolling steps (`_maybe_plan_followup`) via a shared `blackboard`.
- **Self-Evolution & Tool Creation (`plugin_forge`):** When JARVIS lacks a capability or needs an improvement, it uses `forge.create(mode="llm")` and `forge.upgrade` (with AST safety scan + subprocess validation + automatic rollback) to build and improve its own plugins safely.
- **Live Web Research & Knowledge Growth:** JARVIS researches live information (`research.deep_run`, `research.fetch_url`), verifies claims (`research_avis`), and continuously learns cross-session facts, entities, and lessons across channels (`MemoryAPI` with `cross_session=True`, `SemanticStore`, `KnowledgeGraph`).
- **Multi-SLM Shared-Brain Collaboration:** Small local domain specialists (`gguf-fast`, `gguf-lfm`, `gguf-coder`, `gguf-thinker`, `gguf-brain`, `vision_vlm`) coordinate through one shared `MemoryAPI` + `WorklistRun.blackboard` via `llama-swap`, keeping resource usage low while handling full desktop/PC workflows.

## Repository Map
- `src/jarvis_one/platform/`: Kernel primitives (`orchestrator.py`, `memory_api.py`, `model_router.py`, `chat_backends.py`, `plugin_forge.py`, `mcp_server.py`, `system_ops.py`, `stt_router.py`).
- `src/jarvis_one/gateway/`: FastAPI REST/WS server (`app.py`, `routes.py`, `auth.py`, `web/static/`).
- `src/jarvis_one/plugins/`: 26 modular plugins (each exposes `ToolSpec`s and degrades honestly with `available: false` when optional weights are missing).
- `configs/`: YAML configs (`jarvis.yaml`, `plugins.yaml`, `models.yaml`, `profiles/assistant.yaml`, `llama-swap.yaml`, `mcp_servers.yaml`) and `model_manifest.json`.
- `scripts/setup/`: `download_models.py` (reads `configs/model_manifest.json`) and `setup_cloud.sh`.

## Setup in Codex Cloud / Linux
1. Install Python deps (Windows-only packages like `pywin32`/`pywinauto`/`pycaw` are environment-marked and automatically skipped on Linux):
   ```bash
   python3 -m pip install -e . -r requirements/core.txt -r requirements/dev.txt
   ```
2. Run verification without requiring 11 GB of weights:
   ```bash
   python3 -m compileall -q src tests
   PYTHONPATH=src pytest -q tests/unit tests/integration/test_gateway_contract.py tests/integration/test_gateway_lifespan.py
   ```
3. To fetch models from `configs/model_manifest.json`:
   ```bash
   python3 scripts/setup/download_models.py --profile minimal   # or standard / full
   python3 scripts/setup/download_models.py --verify
   ```

## Engineering Contracts & Guardrails
- **Session isolation vs. cross-session recall:** `MemoryAPI.recall(session_id, query)` defaults to `cross_session=False`. Keep that default strict so isolation tests remain valid; pass `cross_session=True` explicitly when recalling across channels.
- **No fabricated availability:** Plugins and backends must report `available: false` with a clear `reason` when weights/binaries are missing; never download weights silently inside runtime tool calls unless explicitly triggered by `scripts/setup/download_models.py`.
- **Plugin safety:** Never add any shipped plugin removal bypass to `plugin_forge.BUILTIN_PLUGINS`; `forge.upgrade` must always keep AST safety scan + subprocess validation + rollback on failure.
- **WhatsApp fail-closed policy:** Inbound WhatsApp messages require a configured `JARVIS_GATEWAY_TOKEN` (`>=32` chars) and `allow_from` allowlist; dangerous actions require single-use DM confirmation codes unless explicitly overridden in owner config.
- **Do not commit artifacts or secrets:** Never commit `models/`, `artifacts/`, `data/`, `.env`, `jarvis_credentials.json`, `social_media_accounts.json`, or temporary forged plugins.

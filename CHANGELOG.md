# Changelog

All notable changes to JARVIS ONE are recorded here.
The project follows a phase-based delivery plan; versions are dated.

## [1.0.0] — 2026-12-13

First unified release. Eight previously separate projects now share one kernel,
one memory, one plugin system and one API.

### Added

- **Kernel + plugin SDK** (`src/jarvis_one`): plugin discovery, lazy per-tool
  setup, event bus, safety levels, gateway, CLI and headless boot.
- **Unified memory** (`platform/memory_api.py`): five tiers with migration of
  2,035 conversation turns, rollback and backups.
- **Voice** (`platform/voice*`, plugins `stt_whisper`, `tts_kokoro`,
  `tts_spark`, `wake_word`, `vad`): STT, TTS, wake word and VAD with honest
  availability reporting.
- **Vision** (`platform/vision*`, plugin `vision_yolo`): YOLO detection,
  capture and description; weights are local-only.
- **Research** (`plugins/research_avis`, `plugins/research_papers`,
  `platform/text.py`): AVIS verification (`verify_claim`, `drift_check`,
  `halt_decision`, `avis_run`) plus a local PDF/TXT/MD index with TF-IDF search.
- **Security** (`plugins/security_burp`, `platform/mcp_client.py`): real MCP SSE
  client, deny-by-default scope allowlist, active-tool approval, redaction and
  JSONL audit. Disabled and passive-only by default.
- **Selectable chat backends** (`platform/chat_backends.py`, plugin
  `model_backends`): Ollama, a kernel-router adapter, and offline Transformers
  backends for legacy models. Missing weights are reported, never downloaded.
- **Desktop automation** (plugin `automation_desktop`): arm/disarm kill switch,
  hard step budgets, screenshot→act plans, approval gates and redacted audit.
  Disabled and safe-mode by default.
- **CLI** (`jarvis`): `doctor`, `up`, `chat`, `status`, `smoke`, `backup`,
  `restore`, `--version`.
- **Backup/restore** (`platform/backup.py`): ZIP of configs + data with manifest,
  dry-run, conflict detection, path-traversal validation and model opt-in.
- **Packaging**: Dockerfile + Compose profiles (`core`, `voice`, `vision`,
  `research`, `security`), cross-platform dependency markers.
- **Documentation**: quick start, plugin authoring, security policy,
  troubleshooting, phase reports and ADR.

### Changed

- Repository restructured into `src/jarvis_one`, `legacy/`, `archive/`,
  `models/`, `configs/`, `docs/`, `requirements/`.
- SQLite-backed memory and one canonical configuration (`configs/jarvis.yaml`).

### Fixed

- 45 broken internal imports and 30 silently failing subsystems from the
  original projects.
- Duplicate plugin exports are ignored instead of re-registered.

### Known limitations

- Desktop automation is real only when `safe_mode: false`; the default release
  ships safe-mode on. The Notepad launch is validated with a fake controller
  and a read-only real-controller probe, not an automated real keypress test.
- Burp integration has a verified synthetic MCP SSE client but was not tested
  against a running Burp instance.
- The UI backend selector is API-only; the React UI still needs the picker.
- Legacy model weights are not bundled, so legacy backends report unavailable
  until a local path is configured.
- The kernel model router is not yet attached to `PluginContext.models`; the
  adapter reports that fact.
- Docker images and compose profiles are written but were not built in the
  development environment (Docker Desktop absent).

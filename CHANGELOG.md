# Changelog

All notable changes to JARVIS ONE are recorded here.
The project follows a phase-based delivery plan; versions are dated.

## [Unreleased]

### Added

- **Built-in web console** at `GET /` (assets under `/ui/*`): plain HTML/CSS/JS
  served by the gateway, no Node build. It provides a backend picker from
  `/api/models/backends`, chat through `/api/chat` with backend/model/
  `available`/`degraded_reason` per turn, and a runtime panel for gateway,
  kernel, plugins, memory, automation and Burp. It never arms automation or
  enables Burp. `apps/web` remains the separate AVIS research visualiser.
- **Gated real acceptance tests.** `scripts/acceptance/test_desktop_real.py`
  launches its own Notepad window, types a unique marker, reads it back via the
  clipboard, and closes only that window; it requires
  `JARVIS_ACCEPT_REAL_INPUT=1` and runs with `safe_mode: false` only in that
  process. `scripts/acceptance/test_burp_real.py` probes a real Burp MCP SSE
  endpoint, lists tools, checks scope allow/deny and the approval gate; it
  requires `JARVIS_BURP_MCP_URL` and skips otherwise.
- **Coverage measurement** (`scripts/dev/coverage_report.py`): runs the branch
  coverage suite, prints a grouped summary, and enforces a 55% floor on
  `platform` + `plugins` + `gateway`. Current: **65.9%** modern layers,
  **24.0%** overall (legacy modules included, reported honestly).
- **System / OS level** (`platform/system_ops.py`, `plugins/system_os`):
  read-only views (system info, processes, disks, network, user, installed
  and running apps, home-confined file listing, autostart status) work while
  disabled; clipboard read/write (length-only audit), notifications, open
  URL/path, launch, terminate, argv shell (no shell string, cwd confined to
  repo/home, capped output), power actions (dry-run default, execution needs
  approval + `confirm`), and per-user autostart set/remove all require
  `enabled: true` + `approved: true` and write a redacted JSONL audit.
  Critical pids and the gateway's own pid cannot be terminated.
- **Scheduler** (`plugins/system_scheduler`): persisted interval (60s–24h),
  daily (`HH:MM`) and one-shot (ISO-8601) jobs executed in-process through
  the registry `tool_runner` (`PluginContext.tool_runner`/`tool_resolver` are
  now wired by `PluginRegistry`). Dangerous tools are refused as job targets.
- **OS CLI**: `jarvis system info|processes|apps|disks|network|user` (read-only,
  `--json`) and `jarvis service status|install|uninstall` (dry-run by
  default, `--execute` applies per-user mechanisms: systemd `--user`, launchd
  LaunchAgent, Windows Scheduled Task with HKCU Run fallback). `jarvis doctor`
  gained OS platform, `psutil` and clipboard checks (all optional).
- **Real system acceptance** (`scripts/acceptance/test_system_real.py`,
  `JARVIS_ACCEPT_SYSTEM=1`): verified live on Windows — info/processes/disks/
  network/user/apps, clipboard round-trip with original restored, autostart
  set/remove round-trip, real argv shell echo, scheduler-created job running
  `system.info` through the registry, power dry-run, and a desktop toast.
  Service install/uninstall also verified live (schtasks denied for the
  non-elevated token, HKCU fallback engaged, status flipped yes/no).
- **User-level file operations**: copy/move/mkdir/archive create+list,
  recursive bounded search, and trash via `send2trash` (reversible — there is
  deliberately no permanent-delete tool). All confined to the repo or user
  home, approval-gated, audited by basename only.
- **Personalization**: wallpaper set (Win32/macOS/gsettings), dark/light
  appearance get/set (unset Windows key now reports `unknown` instead of an
  error), and volume up/down/mute/unmute/set (Windows media keys; absolute
  set and volume-read honestly unavailable there without CoreAudio COM).
- **Wider OS inventory**: startup items (Run keys / XDG autostart /
  LaunchAgents), services (`sc query` / `systemctl` / `launchctl` parsers),
  local users (win32net / `pwd`), Wi-Fi status (netsh/nmcli/networksetup),
  active power scheme (powercfg/pmset/sysfs), log tailing by plain file
  name, gated Windows registry reads (sensitive-named values skipped), and
  per-user environment set/unset via HKCU (value never audited).
- **Monitor + watcher plugins** (both disabled by default): `system_monitor`
  polls metrics with threshold-breach notifications (cooldown-limited);
  `system_watcher` records watchdog file events into a bounded buffer and
  publishes them on the event bus, with optional debounced notifications.
- **Local GGUF backend** (`GGUFChatBackend`): lazy `llama-cpp-python` load,
  wired through `model_backends.legacy` (`kind: gguf` or a `.gguf` path) and
  a ready-made `gguf-local` entry for the on-disk Qwen2.5-1.5B GGUF. Status
  distinguishes runtime-missing from model-missing. **Real local generation
  verified on this machine**: the PyPI source build fails (Strawberry MinGW
  headers lack `THREAD_POWER_THROTTLING_STATE`; no plain CPU wheels are
  published), but upstream's Vulkan `py3-none-win_amd64` wheel installs
  cleanly (URL recorded in `requirements/models.txt`) and the on-disk model
  generates real replies through the backend and `/api/chat` (CPU: seconds
  per token, ~40s first load). Chat e2e/integration checks now budget
  `max_tokens` and generous timeouts for this.
- **Round-2 OS inventory + media**: Bluetooth, displays, printers, GPU,
  sessions, time-sync status, default apps, live connections (state
  filter), installed fonts — all read-only with per-OS parsers. Windows
  volume now goes through CoreAudio via `pycaw` (new core requirement,
  `sys_platform == "win32"`) with media-key fallback; on this machine no
  endpoint is activatable in the session, so volume-get reports that
  precisely instead of numbers. Media transport keys
  (play/pause/next/prev/stop) added behind the usual approval gate.
- **Self-creation (`plugin_forge`)**: JARVIS can now create its own plugins
  through three modes — deterministic templates, caller-supplied code, and
  LLM-drafted code via the kernel model router — all behind an AST import/
  call scan and subprocess validation (compile → import → setup → ping),
  rolled back automatically on failure and registered **disabled** in
  `configs/plugins.yaml`. Companion tools: validate, enable/disable,
  remove (confirm-gated, built-ins refused), self-audit (dirs vs config vs
  tests), and config sync — which immediately repaired real drift (`vad`
  and `wake_word` had no config entries; they ignore the flag, now
  documented). The forge never modifies kernel source and never
  auto-enables generated code.
- **MCP server** (`jarvis mcp` / `jarvis-mcp`, stdio + streamable HTTP):
  exposes all 113 registry tools over MCP (SDK 2.x handler API; the legacy
  decorator server in `tools/` is superseded). Safe/caution tools execute
  with exactly the client's arguments (plugin approval gates still apply);
  `dangerous` tools are refused unless the server is started with
  `JARVIS_MCP_ALLOW_DANGEROUS=1`. Verified live over stdio, including
  calling a forge-created plugin through MCP.
- **Forge+MCP acceptance** (`scripts/acceptance/test_forge_mcp_real.py`,
  `JARVIS_ACCEPT_FORGE=1`): template create → generated pytest passes →
  fresh-registry discovery → enable/disable → MCP round-trip calling the
  forged plugin → LLM-drafted plugin validated on attempt 1 by the local
  GGUF model → cleanup verified. A stdio MCP round-trip also runs in the
  integration suite.
- **Live rediscovery**: `PluginRegistry.refresh_discovery()` re-scans plugin
  packages on a tool-name miss (and the MCP server refreshes before listing
  tools), so forge-created plugins become callable in a running gateway /
  MCP server without a restart.
- **`forge.create_tests`**: generates a conservative smoke test for an
  existing plugin (contract + zero-arg safe probe tools), runs it with
  pytest in a subprocess, and rolls it back on failure. Used to forge a
  kept smoke test for `system_monitor`.
- **STT alignment**: Whisper now loads lazily on first transcription and
  local-only by default (`JARVIS_ALLOW_MODEL_DOWNLOAD=1` opts in), matching
  the hearing agent; `_tool_transcribe` returns honest `available`/`reason`
  and finally forwards its `language` argument.
- **MCP transports proven**: streamable-HTTP round-trip against
  `jarvis mcp --transport http`, plus the Burp plugin's own SSE client
  driven against a real SDK 2.x SSE fixture server serving the JARVIS
  registry (probe/list/scope/dry-run all pass; active-class tools blocked
  by policy). Real Burp Suite itself remains the gated acceptance.
- **Media acceptance** (`scripts/acceptance/test_media_real.py`,
  `JARVIS_ACCEPT_MEDIA=1`): real YOLO weights detected an object in a
  generated image; locally-cached Whisper transcribed silence to empty
  text. Gateway WebSocket ping/chat and the interactive `jarvis chat`
  shell are regression-tested too.
- **Local embedding compatibility** (`memory/embedding_compat.py`): the bundled
  `models/jarvis/memory_embedder` uses custom modelling code written for an
  older Transformers. Encoding used to fail with
  `AttributeError: 'NomicBertModel' object has no attribute
  'get_extended_attention_mask'`, silently disabling archival vectors. The shim
  restores the standard helper before loading and is used by every
  SentenceTransformer loader.
- **Static container validation** (`scripts/dev/validate_containers.py`):
  checks Dockerfile structure, Compose profiles/ports/volumes/healthchecks,
  Linux-installable requirements, and runs `docker compose config` when the CLI
  exists. It explicitly does not claim a built or running image.
- **Kernel model router** (`platform/model_router.py`): ordered preference,
  automatic failover, per-attempt error reporting, and `chat_silent` for legacy
  synchronous pipelines. Attached to `PluginContext.models` by the gateway.
- **Model-backed chat**: `POST /api/chat` and `/api/chat/stream` now generate
  through the router, accept `backend`, `temperature` and `max_tokens`, and
  return `backend`, `model`, `available` and `degraded_reason`. With no backend
  online they return an honest degraded answer instead of a fake reply.
- **Deep web research** (`plugins/research_deep`): `research.deep_status` and
  `research.deep_run` plus `/api/research/deep[/status]`. Disabled by default,
  approval-gated, depth-capped and time-limited.
- `models.*` tools reuse the kernel router registry, so API, chat and tools see
  the same backends and the same failover order.

### Changed

- **Boot is quiet and local.** The legacy `ambient_audio` module used to
  construct a Whisper model during kernel boot, which touched the Hugging Face
  cache and logged an HTTP request even though `voice.enabled` was false. It is
  now skipped unless `voice.enabled` **and** `voice.microphone_enabled` are
  true. When it does run, faster-whisper is called with
  `local_files_only=true` unless `JARVIS_ALLOW_MODEL_DOWNLOAD=1`; set
  `JARVIS_WHISPER_MODEL` to a local model directory to use a specific one.
- **Window focus is verified.** `DesktopControlModule.focus_window` now uses
  `AttachThreadInput`/`BringWindowToTop`, falls back to UI Automation
  `set_focus()`, and returns `False` if the target did not become foreground.
  The desktop acceptance test relies on this to refuse typing into another
  window.
- The console reads `POST /api/security/status` (the route is a POST) and
  surfaces offline/degraded state instead of hiding it.
- `ChatBackendRegistry.from_settings` can omit the kernel adapter
  (`include_kernel=False`), which prevents router self-recursion.
- `research_papers` and `model_backends` plugin discovery now includes the new
  plugin; the gateway discovers 12 plugins.
- **Memory embeddings are local-only.** `MemoryAPI` and `EpisodicStore` load
  `models/jarvis/memory_embedder` (or `memory.embedding_model`), never a
  Hugging Face hub id. `memory.allow_model_download` defaults to `false`; when
  no local model exists the archival tier reports `archival_vector: false`.

### Tests

- **348** unit/integration tests (14 new since the 334-test snapshot),
  gateway e2e **50/50**,
  `jarvis smoke` green with 13/13 modules (legacy ambient audio deliberately
  skipped), 17 plugins and 114 API routes.
- Real desktop acceptance **PASS** on Windows (typed and read back a marker in
  its own Notepad window). Real Burp acceptance **SKIP** because no Burp MCP
  endpoint is available here; the gated script is ready (the Burp client is
  proven against a real local SSE MCP server instead). Real system
  acceptance **PASS** including round-2 inventory and a real GGUF generation
  (`gguf.generate`); Wi-Fi (no WLAN interface reported) and Windows
  volume-read (no activatable CoreAudio endpoint in this session) honestly
  reported unavailable. Real forge+MCP acceptance **PASS** (template and
  LLM-drafted plugins created, validated, called over MCP, removed).
  Real media acceptance **PASS** (YOLO weights + local Whisper).
  Real container acceptance **PASS**: the core image builds (CPU-only torch,
  BuildKit pip cache, `JARVIS_HOME=/app` path resolution) and the container
  answers `/api/health` and serves the console on port 8000 via the Docker
  engine in WSL. Remaining honest gaps: no real Burp instance, no activatable
  CoreAudio endpoint in this session, no WLAN interface, and no elevated
  Windows Service (per-user mechanisms documented).
- Coverage: **65.9%** modern layers, **24.0%** overall.
- Container assets: static validation **PASS** plus a real
  `docker compose config` and build/run acceptance
  (`scripts/acceptance/test_containers_real.py`).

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

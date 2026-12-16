# Phase 9 Report — Hardening, Packaging, Release

- **Date:** 2026-12-13
- **Status:** Complete — JARVIS ONE `v1.0.0`
- **Scope:** CLI, backup/restore, Docker profiles, dependency portability,
  documentation, release validation
- **Tests:** full suite **125 passed** (16 new), gateway e2e **24/24**,
  `jarvis smoke` green
  *(superseded by §15–§17: latest full run 348+ passed, e2e 50/50; see §17)*
- **Post-1.0 follow-ups:** §9 (router + deep research) and §10 (console,
  acceptance tests, coverage, container validation)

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

Status after the post-1.0 follow-ups: item 1 is closed by §10.2 (real
acceptance pass); item 2 has a gated script (§10.3) but no live Burp run;
item 3 is closed by §10.1; item 5 is closed by §9; item 6 is closed by §10.4;
item 8 is statically validated only (§10.5). Items 4 and 7 stand.

## 8. Post-1.0 backlog

1. Add the UI backend picker and automation controls.
2. Validate the Compose profiles on a machine with Docker Desktop.
3. Add real Burp and real keypress acceptance tests behind explicit opt-in.
4. Measure coverage and raise it where the release target requires.

Status: 1 and 3 are delivered (§10.1, §10.2, §10.3); 4 is delivered and gated
on the modern layers (§10.4); 2 is statically validated only and still needs a
Docker host (§10.5). Automation controls remain API/console-status only; the
console deliberately does not arm or drive automation.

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

## 10. Post-1.0 follow-up 2 — console, acceptance, coverage, containers

This closes the remaining feasible backlog. Two items stay environment-gated:
a real Burp run and an actual Docker build.

### 10.1 Kernel-served web console

`GET /` serves `src/jarvis_one/gateway/web/static/index.html`; `/ui/*` is a
`StaticFiles` mount. It is plain HTML/CSS/JS with no build step, because `npm`
is broken on this machine and `apps/web` is the AVIS research visualiser, not a
chat client.

| Panel | Source |
|---|---|
| Backend picker + availability | `GET /api/models/backends` |
| Chat + per-turn metadata | `POST /api/chat` (`backend`, `model`, `available`, `degraded_reason`) |
| Gateway/kernel/plugins/memory | `/api/health`, `/api/status`, `/api/plugins` |
| Automation/Burp status | `/api/automation/status`, `POST /api/security/status` |

The console never calls `arm`, enable or approval routes. `/` sets
`include_in_schema=False`, so the OpenAPI route count remains 44. The built
wheel was inspected and contains `gateway/web/static/{index.html,app.js,styles.css}`,
so the console ships with the package.

Tests: 4 unit checks for `/`, assets, hidden Python source and endpoint usage;
3 e2e checks for index, JS and CSS.

### 10.2 Real desktop input acceptance

`scripts/acceptance/test_desktop_real.py` is opt-in
(`JARVIS_ACCEPT_REAL_INPUT=1`) and Windows-only. It:

1. records existing Notepad windows and refuses to touch them;
2. arms the plugin with an explicit approval and a 10-step cap;
3. launches Notepad and identifies the **new** window;
4. focuses it and refuses to type unless it is foreground;
5. types a unique `JARVIS_ACCEPT_*` marker;
6. selects all/copies and verifies the clipboard;
7. undoes the marker, closes only its own window, disarms, and audits.

Result on this machine: **PASS** — typed and read back 22 characters; the
window was closed and a follow-up enumeration found 0 Notepad windows. No
process was terminated and no pre-existing window was typed into.

This required a real fix in `skills/desktop_control.py`: Windows denies
`SetForegroundWindow` to background processes. `focus_window` now attaches the
target/foreground input queues, calls `BringWindowToTop` + `SetForegroundWindow`,
falls back to pywinauto UIA `set_focus()`, and returns `False` if the target is
still not foreground. Previously it returned `True` without verifying.

### 10.3 Real Burp acceptance (gated, skipped here)

`scripts/acceptance/test_burp_real.py` requires `JARVIS_BURP_MCP_URL`. It
probes the endpoint, lists tools, asserts a lab host is in scope and an
unlisted host is denied, and asserts an unapproved active call stays blocked.
No Burp endpoint exists on this machine, so the script printed
`SKIP: set JARVIS_BURP_MCP_URL ...` and exited 0. This is a skip, not a pass;
the real Burp integration remains unverified until someone runs it.

### 10.4 Coverage

`coverage[toml]` is installed and `scripts/dev/coverage_report.py` runs:
`coverage erase` → `coverage run -m pytest -q` → grouped JSON summary. It fails
if `platform` + `plugins` + `gateway` drop below 55%.

| Group | Branch coverage |
|---|---:|
| platform | 67.1% |
| plugins | 56.3% |
| gateway | 54.3% |
| **modern layers** | **60.2%** |
| overall (`jarvis_one`) | **17.5%** |

The overall number includes `core`, `agents`, `skills`, `ui`, `tools` and
`safety`, which are largely pre-unification code with thin tests. The report
does not claim the old ≥80% target; it states the measured numbers and gates
only the layers this release owns.

### 10.5 Containers

`scripts/dev/validate_containers.py` **PASS** for Dockerfile and Compose. It
checks the base image, non-root `USER jarvis`, `HEALTHCHECK`, `jarvis up` CMD,
required `COPY` lines, no whole-context copy, no model baking, Windows-only
requirements markers, Compose project/services/profiles/ports/volumes, the
security `host.docker.internal` mapping, no privileged services and no port
collisions. It runs `docker compose config` when Docker exists.

Docker is still absent, so it printed the skip and the images remain
**unbuilt/unrun**. Static validation is not a substitute for `compose build`.

### 10.6 Verification

| Check | Result |
|---|---|
| Unit + integration suite | **181 passed** (8 new helper tests) |
| Gateway e2e | **30/30 passed** (3 console checks) |
| `jarvis smoke` | doctor 0 required failures; 13/13 modules; 12 plugins; 44 API routes |
| Real desktop acceptance | **PASS** (own Notepad window, marker verified, closed) |
| Real Burp acceptance | **SKIP** (no endpoint); script ready |
| Coverage | 60.2% modern / 17.5% overall |
| Container static validation | **PASS**; images not built |
| Wheel static assets | console files present in the wheel |

Open items are environmental, not code: run the Burp script against a real
instance and run `docker compose build` on a machine with Docker Desktop.

### 10.7 Local-first bug found during console validation

Validating the console against a real server exposed two issues that unit tests
had missed:

1. **Boot touched the network.** `FinalSystemIntegration` eagerly constructed
   the legacy `ambient_audio` module. `HearingAgent` loaded
   `Systran/faster-whisper-tiny`, producing an HTTPS request to
   `huggingface.co` even though `voice.enabled` and
   `voice.microphone_enabled` were both false. That contradicts the local-first
   contract.
2. **Local embeddings failed at runtime.** The bundled
   `models/jarvis/memory_embedder` custom code called
   `get_extended_attention_mask`, removed from newer Transformers. Every encode
   raised `AttributeError`, so conversation archival logged `EmbeddingError`
   and stored no vectors while health still reported the tier as enabled.

Fixes:

- `FinalSystemIntegration` now accepts settings, loads `configs/jarvis.yaml`
  when omitted, and skips `ambient_audio` unless voice input is explicitly
  enabled with a microphone. Skipped modules are reported in
  `IntegrationStatus.disabled_modules`, not counted as loaded or archived.
- `HearingAgent` honours `JARVIS_WHISPER_MODEL` and passes
  `local_files_only=true` unless `JARVIS_ALLOW_MODEL_DOWNLOAD=1`.
- `memory/embedding_compat.py` installs the standard BERT attention-mask helper
  on `PreTrainedModel` before loading; `memory_module`, `episodic_store`,
  `procedural_store` and `platform/rag` all use it.

Verification: `jarvis smoke` boots 13/13 modules with no Hugging Face access;
direct encode returns a 768-dimension vector; `MemoryAPI.remember`/`recall`
stores and retrieves semantic entries and `forget` succeeds. New tests cover
the integration gate and the attention-mask shim.

## 11. Post-1.0 follow-up 3 — system / OS / application / user level

Adds the operating-system layer the platform was missing, at the same safety
bar as the existing plugins (§10 numbers above are the prior snapshot).

### 11.1 `platform/system_ops.py`

Shared by the plugin and the CLI. Read-only: system info (OS/CPU/RAM/disk/
uptime/battery via psutil with stdlib fallbacks), bounded/filterable process
list and per-pid detail, disks, network interfaces (local only, no external
probe), user profile (env var **names** only), installed-app inventory
(Windows registry uninstall keys, macOS `/Applications`, Linux `.desktop`
files), running windows (Win32 enumeration; psutil processes elsewhere), and
home-confined listing of well-known user folders. Mutating helpers:
clipboard read/write (100k char cap), notifications (WinRT toast via
PowerShell, `osascript`, `notify-send`), URL/path opener with scheme checks,
power plans per OS, and per-user autostart/service mechanisms (systemd
`--user`, launchd, HKCU Run / Scheduled Task) with pure renderers kept
separate from file/command execution for testing.

### 11.2 `plugins/system_os` (disabled by default)

Twenty-one tools. Read views answer while disabled (same pattern as
`model_backends`); clipboard read/write, notify, open, launch, terminate,
shell, power, autostart set/remove require `enabled: true` and
`approved: true`. Shell and launch take argv lists only (never a shell
string), confine `cwd` to the repo or user home, cap output at 8k chars per
stream and enforce a configurable timeout ceiling. Terminate refuses
critical pids (0/1/4) and the gateway's own pid. Power is dry-run unless
`dry_run: false` plus `confirm` equals the action. Every gated call writes
a redacted JSONL audit (`data/logs/system_audit.jsonl`): lengths, hosts and
`argv[0]` only — never clipboard text, typed text or stdout.

### 11.3 `plugins/system_scheduler` (disabled by default)

Persisted jobs (`data/schedules.json`) of three kinds — interval
(60s–24h), daily `HH:MM`, one-shot ISO-8601 — executed by an asyncio loop
through the registry. `PluginRegistry` now wires
`PluginContext.tool_resolver`/`tool_runner` (`run_tool` filters kwargs to
the target handler's signature), so scheduled execution goes through the
same lazy per-tool setup as everything else. Jobs may only target
safe/caution tools; dangerous targets are refused at creation. One-shots
disable themselves after firing; every run records status, duration and a
redacted summary and is audited.

### 11.4 CLI and doctor

- `jarvis system info|processes|apps|disks|network|user` — read-only, `--json`.
- `jarvis service status|install|uninstall` — dry-run plan by default;
  `--execute` applies the per-user mechanism. On Windows the plan tries a
  Scheduled Task (ONLOGON) running a generated `.cmd` launcher and falls
  back to the HKCU Run key when Task Scheduler denies creation; the result
  reports which mechanism took effect.
- `jarvis doctor` gained optional OS-platform, `system: psutil` /
  `win32clipboard` and clipboard-backend checks.
- Gateway: 25 new routes (`/api/system/*`, `/api/schedules/*`); the console
  runtime panel now shows OS, CPU, RAM and schedule state.
- The autostart Run value now points at the generated launcher script
  instead of an inline `cmd /c ... && ...` string.

### 11.5 Verification (this machine, Windows 11)

| Check | Result |
|---|---|
| Unit + integration suite | **244 passed** (63 new) |
| Gateway e2e | **37/37 passed** (7 system/scheduler checks) |
| `jarvis smoke` | 13/13 modules; **14 plugins**; **69 routes** |
| Real system acceptance (`JARVIS_ACCEPT_SYSTEM=1`) | **PASS** — info/processes/disks/network/user/apps, clipboard round-trip (original restored), autostart round-trip, argv shell echo, scheduler job executing `system.info` via the registry, power dry-run, desktop toast |
| `jarvis service install/uninstall --execute` | **PASS** — schtasks denied (non-elevated token) → HKCU Run fallback installed → status yes → uninstall → status no |
| Coverage (fresh run) | platform 64.7%, plugins 60.9%, gateway 58.9% → **62.2% modern / 20.0% overall** |

Still environmental, unchanged: real Burp run, `docker compose build`, and a
true elevated Windows Service (per-user logon startup is the documented
substitute). Local GGUF inference remains excluded from core (needs a C++
toolchain) and legacy weights remain unbundled — both report honestly.

## 12. Post-1.0 follow-up 4 — files, personalization, inventory, GGUF backend

Extends the OS layer (§11) to day-to-day user-level work. §11 numbers above
are the prior snapshot.

### 12.1 File operations (`system_ops` + `system_os`)

Copy/move/mkdir/archive-create/archive-list, recursive bounded search, and
trash via `send2trash`. Everything is confined to the repo or user home;
copy/move refuse to overwrite unless `overwrite=true`; the repo root and
home directory itself cannot be trashed; there is deliberately **no**
permanent-delete tool. Gated handlers audit basenames only.

### 12.2 Personalization

Wallpaper set (Win32 `SystemParametersInfoW` / Finder osascript / gsettings),
dark/light appearance get/set (a missing `Personalize` key — this machine —
now reports `mode: unknown, available: true` instead of an error), and
volume up/down/mute/unmute/set. Windows absolute-set and volume-read are
reported unavailable (media keys only; reading needs CoreAudio COM) rather
than faked.

### 12.3 Wider inventory

Startup items across Run keys, XDG autostart and LaunchAgents; services via
`sc query` / `systemctl` / `launchctl` parsers; local users via win32net /
`pwd`; Wi-Fi via netsh/nmcli/networksetup; active power scheme via
powercfg/pmset/sysfs; log tailing confined to `data/logs` by plain file
name; gated registry reads that skip sensitive-named values; and Windows
per-user env set/unset with the value never audited.

### 12.4 Monitor and watcher plugins

`system_monitor`: polling loop, bounded history, breach detection with
per-metric notification cooldown. `system_watcher`: watchdog events into a
bounded buffer plus `system.file_event` bus events, optional debounced
notifications, start/stop behind approval. Both disabled by default.

### 12.5 GGUF backend — attempted for real, honestly blocked here

`GGUFChatBackend` (lazy `llama-cpp-python`, `kind: gguf` or `.gguf` suffix
in `model_backends.legacy`, plus a ready `gguf-local` entry for the on-disk
Qwen2.5-1.5B) is implemented and fake-loader tested. Installing the runtime
was attempted three ways on this machine: source build with Strawberry GNU
gcc fails (`THREAD_POWER_THROTTLING_STATE` is absent from its MinGW
headers, defines don't help), the `_WIN32_WINNT=0x0A00` retry fails the
same way, and upstream publishes no plain CPU `win_amd64` wheels (only
CUDA/Vulkan/HIP/Metal variants). So `gguf-local` currently reports
`available: false` — with the precise reason (`runtime_installed: false`,
`model_present: true`) instead of a generic offline message. On a machine
with MSVC it needs no code change.

### 12.6 Verification

| Check | Result |
|---|---|
| Unit + integration suite | **288 passed** (44 new) |
| Gateway e2e | **44/44 passed** |
| `jarvis smoke` | 13/13 modules; **16 plugins**; **96 routes** |
| Real system acceptance | **PASS** — incl. sandbox file ops (mkdir/copy/archive/move/trash), startup/services/users/logs, registry read, env set/unset round-trips, monitor sample, live watcher file event; Wi-Fi and Windows volume-read reported unavailable on this machine |
| Coverage (fresh) | **63.0% modern / 21.8% overall** |

Remaining environmental items are unchanged: real Burp, Docker build,
elevated Windows Service, GGUF runtime (toolchain), unbundled legacy
weights. Everything else in the system/OS/application/user surface is
implemented, gated, audited and tested.

## 13. Post-1.0 follow-up 5 — GGUF works for real; round-2 inventory

### 13.1 GGUF runtime solved via the Vulkan wheel (corrects §12.5)

Upstream publishes no plain CPU `win_amd64` wheel on PyPI, but the
`v0.3.38-vulkan` GitHub release ships a `py3-none-win_amd64` wheel that
includes the CPU backend. Installed from that URL (recorded in
`requirements/models.txt`), `llama_cpp` imports and the existing
`GGUFChatBackend` generates real replies from the on-disk
Qwen2.5-1.5B: status reports `available: true`, and a live generation
returned "Hello! How can I assist you today? …" in ~47s including model
load. `/api/chat` now answers through `gguf-local` as the last-resort
fallback when Ollama/HF backends are offline; e2e and lifespan chat
checks budget small `max_tokens` with generous timeouts accordingly.
The earlier toolchain blockers (MinGW headers, no PyPI wheels) still
stand for the source build — the wheel is the supported path here.

### 13.2 Windows volume via CoreAudio (`pycaw`)

`get_volume`/`set_volume` now try `pycaw` (added to
`requirements/core.txt` for `win32`) before media keys, giving absolute
set and mute state where an endpoint is activatable. On this machine
every enumerated endpoint fails activation (`AUDCLNT_E_DEVICE_INVALIDATED`,
no default console endpoint in this session), so the honest result is
`available: false` with that reason and media-key fallback for
up/down/mute — the code path is fake-tested end to end.

### 13.3 Round-2 inventory + media keys

Read-only: Bluetooth (PnP/bluetoothctl), displays and GPU
(Win32_VideoController / xrandr / system_profiler parsers), printers
(Get-Printer / lpstat), sessions (quser/who), time-sync (w32tm — service
not started here, reported as such — / timedatectl / systemsetup),
default apps (HKCU UserChoice / xdg-mime), live connections with state
filter (28 listeners seen here), and installed fonts (145 here).
`system.media` sends transport keys behind the usual approval gate and
is deliberately not pressed during acceptance.

### 13.4 Verification

| Check | Result |
|---|---|
| Unit + integration suite | **304 passed** |
| Gateway e2e | **49/49 passed** |
| `jarvis smoke` | 13/13 modules; 16 plugins; **106 routes** |
| Real system acceptance | **PASS** incl. `gguf.generate` real reply, displays/GPU/sessions/fonts/default-apps real values |
| Coverage (fresh) | **63.2% modern / 22.4% overall** |

Genuinely remaining, all environmental: real Burp instance, Docker
build, elevated Windows Service, bundled legacy HF weights, and a
session with an activatable audio endpoint for volume-read proof.

## 14. Post-1.0 follow-up 6 — self-creation (forge) + MCP server

### 14.1 `platform/plugin_forge.py` + `plugins/plugin_forge`

Self-creation with professional boundaries: the forge writes **new**
plugin packages only — never kernel source — and registers them
disabled. Three creation modes (template / caller-supplied code /
LLM-drafted via `PluginContext.models.chat_silent`) all pass an AST
import/call scan (`os`/`sys`/`subprocess`/network/`open`/`eval` banned
in generated code) and subprocess validation (compile → import →
setup → ping-tool invocation, in a child process so generated code
never runs in the gateway during validation). Failures roll back
files+test automatically; LLM mode feeds scan/validation errors back
for one retry. Enable/disable flip `configs/plugins.yaml` entries
(comment-preserving line edits); remove requires `confirm == name`
and refuses built-ins. `forge.audit` compares plugin dirs, config
entries and test files; `forge.sync_config` repairs drift — it
immediately found that `vad` and `wake_word` had no config entries
(they ignore the flag entirely; now documented in config).

The legacy `core/capability_forge.py` (LLM writes a script into
`src/tools/dynamic`, sandbox-executed) is superseded by this pipeline;
the legacy module remains archived, not wired into the plugin mesh.

### 14.2 MCP server (`platform/mcp_server.py`, `jarvis mcp` / `jarvis-mcp`)

The installed SDK is mcp 2.3.0 (handler-based `Server`), against which
the legacy decorator-style `tools/mcp_tool_server.py` is broken; the new
server uses `on_list_tools`/`on_call_tool`. Definitions are built from
declared `ToolSpec`s without setting plugins up (113 tools); calls go
through the same lazy `ensure_tool` + `run_tool` path as the gateway.
Policy: dangerous tools refused unless
`JARVIS_MCP_ALLOW_DANGEROUS=1`; caution tools receive exactly the
client's arguments (plugin approval gates still decide). Transports:
stdio (default) and streamable HTTP (`--transport http`, `/mcp`).

### 14.3 Verification

| Check | Result |
|---|---|
| Unit + integration suite | **334 passed** (30 new; incl. real MCP stdio round-trip test) |
| Gateway e2e | **50/50 passed** |
| `jarvis smoke` | 13/13 modules; **17 plugins**; **113 routes** |
| Real forge+MCP acceptance | **PASS** — template plugin created/validated/disabled-registered, generated pytest green, fresh-registry ping, enable/disable, MCP list+call of the forged plugin, `system.shell` refused by MCP policy, LLM-drafted plugin validated on attempt 1 by the local GGUF model, sync idempotent, cleanup verified |
| Coverage (fresh) | **64.5% modern / 23.5% overall** |

Self-improvement scope, stated plainly: JARVIS can audit its own plugin
mesh, repair config drift, and create+validate new plugins through
approval gates. It does not modify kernel source, auto-enable generated
code, or run unattended dangerous actions — those remain human decisions
by design.

## 15. Post-1.0 follow-up 7 — correctness sweep: rediscovery, transports, STT, media

### 15.1 Live rediscovery

`PluginRegistry.refresh_discovery()` re-scans the package the registry was
discovered from (fixed during testing: it initially always re-scanned the
default package). `ensure_tool` now retries once after a refresh on a
miss, and the MCP server refreshes before listing tools — a forge-created
plugin is callable in a running gateway/MCP server without a restart.

### 15.2 MCP transports proven both ways

Streamable HTTP round-trip (`jarvis mcp --transport http`) passes in the
integration suite. For the Burp direction, `scripts/dev/mcp_sse_fixture_server.py`
serves the real JARVIS registry over legacy SSE (SDK 2.x
`SseServerTransport`), and the security_burp plugin's own `MCPSSEClient`
drives it: probe connected, 100+ tools listed, scope check in-scope,
read-class dry-run passes policy, active-class call blocked. Real Burp
Suite remains the gated acceptance (no Burp here), but the client path is
no longer synthetic-only.

### 15.3 STT alignment + real-cause test change

`stt_whisper` loaded its model eagerly at setup and downloaded from the
Hub by default — inconsistent with the local-only rule applied to the
hearing agent. It now loads lazily on first transcription,
`local_files_only` unless download is opted in, forwards `language`, and
returns honest `available`/`reason`. The old "without model" unit test
now documents the lazy-load contract (the cached model transcribes
silence to empty text, language detected).

### 15.4 Real media + shell

Media acceptance (`JARVIS_ACCEPT_MEDIA=1`): the on-disk YOLO weights
detected an object in a generated image; cached Whisper transcribed
silence via the local-only path. Gateway WebSocket ping/chat is covered
in the lifespan suite; the interactive `jarvis chat` shell was driven
with piped `status`/`exit` and shut down cleanly (13/13 modules, all
memory tiers healthy).

### 15.5 Self-improving tests

`forge.create_tests` generates a conservative smoke test for an existing
plugin (contract + zero-arg safe probes), runs it via pytest in a
subprocess, rolls back on failure, and never overwrites. The acceptance
run forged `tests/unit/test_system_monitor_plugin.py`, which passed and
was kept — it now runs as part of the suite.

### 15.6 Verification

| Check | Result |
|---|---|
| Unit + integration suite | **342 passed** |
| Gateway e2e | **50/50 passed** |
| Smoke | 13/13 modules; 17 plugins; **114 routes** |
| MCP HTTP + Burp-over-SSE integration | **PASS** |
| Real media acceptance | **PASS** (YOLO + Whisper) |
| Coverage (fresh) | **65.9% modern / 23.9% overall** |

Docker: a real Engine build was started in WSL2 (Docker 29.1.3 +
Compose 2.40.3 installed there); completed in §16.

## 16. Post-1.0 follow-up 8 — containers real, headless/plugin isolation hardening

### 16.1 Docker core image: built, started, verified

Building the core image for real (WSL engine) surfaced four defects, each
fixed and committed:

- The PyPI Linux torch wheel dragged in a multi-gigabyte CUDA stack. The
  Dockerfile now preinstalls CPU-only torch (and torchaudio/torchvision only
  for the voice/vision profiles) from the PyTorch CPU index and uses a
  BuildKit pip cache mount so interrupted builds resume.
- `evdev` (pynput's Linux backend) needs kernel headers to compile; the image
  installs `build-essential`/`linux-libc-dev` only for the build and purges
  them in the same layer.
- Headless Linux crashed boot: `import pyautogui` raises `KeyError: 'DISPLAY'`,
  not `ImportError`. `desktop_control` now catches `Exception`, and all 30
  legacy optional imports in `final_integration` do the same (recorded as
  import failures, never fatal).
- `REPO_ROOT` was derived by walking up from `__file__`, which inside a wheel
  install resolves to site-packages (`/usr/local/lib/python3.12/data`). Paths
  now resolve via `JARVIS_HOME` first (image sets `/app`), then a source
  checkout, then `/app`, then the cwd. The container boots as the non-root
  user and writes only under `/app`.

Result: `jarvis-one:core` builds and the container answers
`GET /api/health` (200, memory tiers up) and serves the console (`GET /` 200).
`scripts/acceptance/test_containers_real.py` (`JARVIS_ACCEPT_CONTAINERS=1`)
automates build → up → health → console → down and passes. The WSL
client-session lifecycle that kept killing long builds was worked around with
a Windows scheduled task; that is local tooling, not part of the product.

### 16.2 Plugin discovery isolation

`PluginRegistry.discover()` imports every plugin module; one broken import
(missing optional dep, e.g. `vad` without `torchaudio` in the core image)
previously aborted discovery for all remaining plugins. Imports are now
isolated per module, failures are recorded in `registry.failures`, and
`vad`/`wake_word` treat their audio deps as optional (lazy-degrade with an
honest reason). `registry.status()` can no longer raise on a broken
`tools()`.

### 16.3 Forge on read-only configs

`configs/` is mounted read-only in Compose. The forge now catches `OSError`
on every config writer: create/LLM-create roll back the generated package,
enable/disable/sync/remove return `plugin config is not writable` and audit
the failure. Covered by tests with a simulated read-only config.

### 16.4 Verification

| Check | Result |
|---|---|
| Unit + integration suite | **348 passed** |
| Gateway e2e | **50/50 passed** |
| Smoke | 13/13 modules; 17 plugins; 114 routes |
| Real container acceptance | **PASS** (build + health + console, core profile) |
| Static container validation | PASS (incl. real `compose config`) |
| Coverage (fresh) | **65.9% modern / 24.0% overall** |

Remaining honest gaps (unchanged): no real Burp instance (SSE fixture +
dry-run policy proven instead), no activatable CoreAudio endpoint in this
session (volume read unavailable; media keys work), no WLAN interface
reported, and no elevated Windows Service (per-user logon startup instead).

## 17. Post-1.0 follow-up 9 — production hardening: service, auth, integrity, all profiles, Ollama

This section supersedes the remaining-gaps line above and the §15.6/§16.4
snapshots.

### 17.1 True Windows Service (verified live)

`platform/winservice.py` hosts the gateway as a real Windows Service
(`JARVISOneGateway`): main thread calls `StartServiceCtrlDispatcherW`, SCM
invokes ServiceMain, which registers the control handler, reports
START_PENDING (checkpoint + wait hint) before heavy imports, RUNNING only
after the server binds, and STOP_PENDING→STOPPED on control. Defects found
and fixed along the way: `binPath=` must be a separate argv token (a leading
space in ImagePath made SCM refuse with error 87); pywin32's
`HandleCommandLine` cannot dispatch a bare script (usage exit), hence the
direct `ctypes`/advapi32 implementation; `SERVICE_CONTROL_SHUTDOWN` is 5
(4 is INTERROGATE, now re-reports state); uvicorn's `server.started` is a
bool in this version, not an Event. Verified: install → RUNNING → healthy
13/13 → clean stop → restart → healthy. `jarvis service status` reports the
service and its state; uninstall tolerates already-missing services;
install over an existing service updates its config (`sc config`, 1073 path).

### 17.2 Gateway auth + fail-closed bind

Optional bearer token (`JARVIS_GATEWAY_TOKEN` env or `gateway.auth_token`),
constant-time bytes comparison, `/api/*` gated (health exempt, OPTIONS
preflight exempt, `WWW-Authenticate: Bearer`), WebSocket via header or
`?token=` (close 4401). Non-loopback binds without a token refuse to start
in every launcher (lifespan backstop, `jarvis up`, `jarvis-gateway`, Windows
Service, containers via compose passthrough). Console injects the token
from localStorage (prompt on first 401). CORS restricted to loopback
origins. This makes the Docker profiles safe to publish by default *with* a
token set; without one they refuse to start, which is intentional.

### 17.3 Backup integrity, audit retention, log rotation

Backups carry a SHA-256 manifest verified on restore before any mutation
(tamper aborts; legacy archives restore with `verified: false` reported).
Forced overwrites first write a `backups/pre-restore-*.zip` safety snapshot
(failure aborts; `--no-safety-snapshot` opts out). Audit logs prune to the
newest archives (also at startup) and rotation stamps cannot collide; the
main log is now a `RotatingFileHandler` (10 MiB × 5). Backups remain
unencrypted ZIPs — integrity, not confidentiality (documented).

### 17.4 Security fixes from coverage audit

File copy/move refuse repo-root/home destinations and ancestor/nested
overwrite targets; scheduled jobs re-verify tool safety at run time
(dangerous or unverifiable tools are blocked, never executed from a
hand-edited `schedules.json`) and pass `approved` without kwarg collision;
forge registration inserts under `plugins:` instead of EOF and the safety
scan also bans `create_subprocess_*`/`getattr` (with an honest
"defence-in-depth, not a sandbox" note — validation still executes
`setup()`); scope allowlists normalize ports/brackets (`localhost:8080`
now matches); the Ollama probe verifies the configured model is pulled;
`doctor` accepts port 8000 when a healthy JARVIS gateway owns it and checks
`kokoro_onnx` by its real module name; GGUF generation accepts a JSON
Schema and constrains decoding with a llama.cpp grammar.

### 17.5 All container profiles built and verified

Core, vision and voice images all build with final code (CPU torch family
per profile; voice adds `openwakeword --no-deps` because its
`tflite-runtime` dep has no cp312 wheels — the plugin uses ONNX only).
Verified: `pip check` clean except the intentional openwakeword note;
`torch`/`torchaudio`/`torchvision` (`+cpu`), `cv2`, `ultralytics`,
`faster_whisper`, `kokoro_onnx`, `sounddevice`, `soundfile`, `onnxruntime`
import; each profile answers `/api/health` (core also serves the console
via the acceptance script). Builds run under systemd units inside WSL —
naive client-attached builds kept dying with `context canceled` when the
WSL client session ended, and two earlier attempts exposed the real
operational lesson of this round: C: filled to 0 bytes, the WSL ext4
remounted read-only mid-build, and the VHDX had to be pruned + compacted
(52.3 GB → 27.7 GB) before builds were reliable again.

### 17.6 Ollama real; Burp staged; hardware gaps final

Ollama installed (silent InnoSetup), `qwen2.5:3b` pulled to D: via
`OLLAMA_MODELS`, `/api/tags` verified; doctor and backend status green
(first-load inference can OOM-retry under RAM pressure — noted honestly).
Burp: official Community jar 2026.3.3 downloaded and CRC/SHA verified to
`D:\burp\`, extension pre-registered via user-options JSON; the licence
acceptance and the extension's MCP-enable toggle are the machine owner's
GUI steps, after which the gated acceptance should pass. Audio: all 9
CoreAudio endpoints remain `NotPresent` with no default endpoint (Realtek
codec on the generic Microsoft driver) — only an OEM driver or virtual
audio device could change that, and neither creates physical output.
WLAN: no 802.11 device exists in the machine at all (present or phantom);
Wi-Fi reporting needs new hardware. Both are reported honestly by the
system tools.

### 17.7 Verification

| Check | Result |
|---|---|
| Unit + integration suite | **398 passed** |
| Gateway e2e | **50/50 passed** |
| Smoke | 13/13 modules; 17 plugins; 114 routes |
| Windows Service | **RUNNING**, healthy 13/13, clean stop/start cycle |
| Container acceptance (core) | **PASS** (build + health + console) |
| Vision/voice containers | **PASS** (imports + health) |
| Ollama backend | **PASS** (tags lists qwen2.5:3b; doctor green) |
| Coverage (fresh) | **65.2% modern / 24.4% overall** |

Research adopted this round (2026 web scan): structured outputs via
llama.cpp grammars (§17.4). Queued with evidence, not yet built: local
cross-encoder reranker + BM25 hybrid memory retrieval, MCP 2025-11-25
elicitation/sampling, Qwen3-VL screenshot plugin, sherpa-onnx STT,
offline eval harness. Each is offline-feasible; none is claimed shipped.

## 18. Post-1.0 follow-up 10 — research wave built for real (10-agent parallel build)

Every item below was built by parallel agents with real downloads and
real-execution proofs (no simulated/demo outputs); the parent re-verified
the headline tests independently.

- **Reranker + hybrid memory**: Qwen3-Reranker-0.6B downloaded (1.21 GB);
  `memory_rerank` plugin (rank/hybrid/status, BM25-Okapi + RRF + real
  CrossEncoder) and MemoryAPI integration (`memory.rerank_enabled: true`,
  overfetch ×3, honest dense fallback with `rerank_applied:false` + reason,
  `last_recall` in health). Real scores verified (relevant +7.6 vs −11).
- **MCP 2025-11-25**: per-tool `outputSchema` (permissive derived; strict
  for built-in sampling tools), `structuredContent`, local sampling tool
  (`mcp.sampling.complete` → GGUF/Ollama, proven live), true wire sampling
  (`mcp.sampling.ask_client`, capability-gated), caution-tool elicitation.
  MCP Tasks proven unsupported by SDK 2.3.0 at wire level (no fake task
  store; honest `mcp_tasks_unsupported` refusal, tool never executed).
- **Qwen3-VL vision plugin**: Qwen3-VL-2B GGUF + mmproj (1.93 GB) downloaded;
  `vlm.describe`/`vlm.ocr` real inference verified (description pixel-accurate;
  OCR token budget tightened after a proven repetition loop).
- **sherpa-onnx STT**: Moonshine-tiny int8 (124 MB) transcribed synthesized
  SAPI speech word-perfect. Parakeet-TDT v2/v3 int8 crash *every*
  sherpa-onnx release 1.8.11–2.0.4 at load (int8 decoder lacks
  `vocab_size` metadata) — proven across 7 versions, quarantined weights
  deleted; Moonshine remains.
- **Qwen3-TTS plugin**: llama.cpp nightly Windows binaries + official
  12Hz-1.7B-Base GGUF pair (no official 0.6B GGUF exists); synthesized
  speech transcribed back word-perfect by sherpa (8/8 words).
- **Ollama structured outputs**: `format` JSON-Schema POST + subset
  validator + router pass-through; proven live (Paris/Tokyo JSON).
- **Qwen3-1.7B default**: A/B (gguf suite tie 4/4; plain prompts 3/3 vs
  2/3 after the chat-template fix) promoted Qwen3 to `gguf-local`
  (Unsloth Q4_K_M — official repo ships Q8_0 only, hash verified);
  Qwen2.5 kept as `gguf-qwen25`. Backend now uses chat template,
  qwen3 `/no_think`, think-stripping, presence penalty.
- **RF-DETR vision plugin**: ORT-direct nano detector; weights from
  Roboflow's official CDN (MD5 verified), exported ONNX (114 MB); real
  COCO-photo detections identical to torch path (cats 0.96).
- **Offline eval harness** (`scripts/eval/`): 11/11 deterministic cases
  pass for real (GGUF grammar tool-calls, memory recall incl. session
  isolation, backend-status vs raw `/api/tags` ground truth).
- **Hardening from audits**: gateway exception contract (503/400/500 JSON,
  no stack leaks, streaming-safe) + 61 contract tests proving zero
  kwarg drift; memory tier-failure honesty (`last_remember_result`,
  `remember_failed` counter, malformed `fact:` rejected); scope scan now
  flags bare hosts under any key (benign-corpus guarded) and redaction
  strips padded sensitive keys (a live ` Cookie` leak is fixed); forge
  scan denylist for dangerous platform submodules + alias/reference bans
  (28-row adversarial corpus; residual bypasses documented honestly);
  MCP client lifecycle fixes (mid-call disconnect, connect coalescing,
  timeout cancellation; coverage 53%→84%); CLI shell crash-proofing and
  settings coercion fixes (127 tests).
- **BGE-M3 evaluated, not adopted**: accuracy tied with incumbent
  nomic-bert at ceiling, 3.5× slower batch, 4.2× disk, incompatible
  dims — download deleted, no code change (evidence in artifacts).

### Verification (§18)

| Check | Result |
|---|---|
| Unit suite | **791 passed**, 1 skipped (TTS real smoke is opt-in; verified separately with `JARVIS_QWEN3_TTS_REAL=1`) |
| Integration suite | **86 passed** |
| Real-model smokes | reranker, VLM describe, sherpa transcribe, RF-DETR detect, Qwen3-TTS→sherpa round-trip, Ollama structured, GGUF grammar + plain A/B — all executed live |
| Coverage (unit suite) | **65.8% modern / 27.7% overall** — full-suite coverage run crashes natively in the torch embedder under tracing on this host (pre-existing flake; last full measurement §17: 65.2% / 24.4%) |

Operational note: C: filled to 0 bytes twice during this work (Docker
build cache in the WSL VHDX). The WSL distro was deleted by owner decision
after compaction (57 GB free on C: afterwards); recreating it restores the
Docker path from `docker/README.md`. JARVIS native (Windows Service, venv,
models on D:) never depended on it.

## 19. Post-1.0 follow-up 11 — wave 3: remaining research built, honestly bounded

Built by 10 parallel agents + foreground integration, each with real proofs:

- **Parakeet STT solved**: the int8 v2/v3 "crash" was the generic
  transducer path; `model_type="nemo_transducer"` loads and transcribes
  correctly (word-perfect on SAPI speech). Plugin now prefers
  `parakeet-v3-patched` → float → Moonshine. Moonshine remains fallback.
- **OmniParser grounding**: detector real (official weights, hash-verified;
  Search button 0.939 on generated GUI, 15 elements). Florence captioner is
  incompatible with transformers 5.27 (three proven routes) — weights
  deleted, plugin returns honest boxes-only with `best_match: null`.
- **PaddleOCR-VL proven working** natively on Windows (isolated
  `artifacts\paddle-env`, main venv untouched via `python -S`): real
  document→Markdown+table extraction (~2–3 min/page CPU). Plugin
  `document_paddleocr` wraps it via subprocess worker.
- **MCP Apps built**: `ui://jarvis/dashboard` live-rendered resource +
  `mcp.dashboard` tool with `_meta.ui`; proven over stdio (counts change
  per read). 2025-11-25 sieve drops the extensions capability (documented).
- **VLM Vulkan verified, CPU default kept**: offload engages (29/29
  layers, mtmd on Vulkan0) but end-to-end speedup reversed in the
  uncontended pair (GPU 66s vs CPU 48s) and one run natively aborted
  under RAM pressure — uncatchable — so `auto` is opt-in, default CPU.
  OCR budget tightened to 128 after a proven repetition loop.
- **Eval harness extended**: STT suite (sherpa + whisper, WER 0.000 on
  all fixtures) and rerank suite (hybrid corrects a BM25-baseline miss);
  full eval 19/19.
- **Research-wave acceptance**: one gated script proving 8 live steps
  (GGUF/Ollama structured, reranked recall, RF-DETR, VLM describe,
  sherpa transcribe, Qwen3-TTS synth, MCP sampling) — all PASS.
- **Gateway TrustedHost + docs gating**: DNS-rebinding guard (400 on
  foreign Host, loopback/testserver/allowlist pass), `/docs`+`/openapi.json`
  behind the token when configured; full behavior matrix test-pinned.
- **Coverage round 3**: events semantics characterized (no bug),
  wake-word sync-callback crash + stop/restart thread-orphan bugs fixed,
  main-log rotation tests.
- **BGE-M3 rejected on evidence** (tie accuracy, 3.5× slower, 4.2× size);
  download deleted, incumbent nomic-bert kept.

### Verification (§19)

| Check | Result |
|---|---|
| Unit suite | **927 passed**, 1 skipped (TTS real smoke opt-in; verified separately) |
| Integration suite | **88 passed** |
| Real-model proofs | Parakeet transcribe, OmniParser ground, PaddleOCR parse, VLM describe (CPU+Vulkan), MCP Apps round-trip, eval 19/19 — all executed live |
| Coverage | last clean unit-suite measurement **65.8% modern / 27.7% overall** (§18); fresh full runs crash natively in torch embedder load under coverage tracing on this host (pre-existing flake, also seen uncoverage-traced) — not re-measured this round, stated honestly |

Wave-1 VLM agent's own report was superseded by foreground verification
(describe pixel-accurate) plus the wave-3 Vulkan agent's work on the same
plugin; no capability is claimed beyond what was executed.

## 20. Post-1.0 follow-up 12 — wave 4: Burp live, Parakeet solved, MCP Apps, chunked QA/coverage tooling

- **Burp MCP endpoint LIVE**: official Community jar downloaded/verified,
  extension pre-registered, GUI driven to enable the MCP server
  (127.0.0.1:9876, unsafe/external off). Real acceptance PASS: connected,
  51 tools, scope allow/deny correct, active calls gated. (Endpoint lives
  while Burp runs; the acceptance script's stale `allowed` key was fixed
  to the real `in_scope` shape.)
- **Parakeet solved**: root cause was the generic transducer path, not
  the model — `model_type="nemo_transducer"` transcribes word-perfect on
  sherpa-onnx 2.0.4; plugin prefers parakeet-v3-patched → float →
  Moonshine. (Earlier "crashes on every version" verdict superseded.)
- **OmniParser**: detector real (hash-verified weights, 16 boxes on
  generated GUI incl. Search @0.939); Florence captioner incompatible
  with transformers 5.27 (three proven routes) — honest boxes-only
  fallback (`best_match: null`), caption weights deleted.
- **PaddleOCR-VL proven natively**: isolated `artifacts\paddle-env`
  (main venv untouched), real document→Markdown/table extraction;
  `document_paddleocr` plugin via subprocess worker (~2–3 min/page CPU).
- **MCP Apps**: `ui://jarvis/dashboard` live-rendered resource +
  `mcp.dashboard` tool, proven over stdio (2025 sieve drops the
  extensions capability — documented).
- **VLM Vulkan**: offload engages on Vega 8 but end-to-end speedup
  unreliable (reversed when uncontended) + native-abort risk under RAM
  pressure → CPU default kept, tested `auto` opt-in. VLM completeness
  audit fixed 6 bugs (silent model substitution, handler fallback,
  setup crash on bad numerics, token-budget fallthrough, alias field).
- **Eval extensions**: STT suite (sherpa+whisper WER 0.000) + rerank
  suite (hybrid corrects BM25 miss); full eval 19/19.
- **Gateway**: TrustedHost DNS-rebinding guard + `/docs`/`/redoc`/
  `/openapi.json` token gating (security re-audit found+fixed the
  `/redoc` bypass; 113-case matrix). Route contract suite: 61 tests,
  zero kwarg drift.
- **Tooling**: chunked test runner (`scripts/dev/run_tests_chunked.ps1`,
  crash-retry + incremental summary), chunked coverage in
  `coverage_report.py --chunked` (survives native crashes, explicit
  INCOMPLETE caveat; measured 66.0%/28.8% over completed chunks),
  WSL/Docker recreate scripts, Ollama ONLOGON scheduled task.
- **BGE-M3 rejected on evidence** (tie, slower, larger; download deleted).

### Verification (§20)

| Check | Result |
|---|---|
| Tests collected | 1050 unit + 88 integration = **1138** |
| Executed green | unit chunks 290+162+475, h–o remainder re-run 162, security matrix 113, VLM audit suite, integration 88, e2e 50/50, eval 19/19 (1 opt-in TTS skip; verified separately with env) |
| Burp acceptance | **PASS** (51 tools, scope, gating) |
| Smoke | 24 plugins, 114 routes, doctor green |
| Coverage | chunked run: 66.0% modern / 28.8% overall over completed chunks (unit-h-o excluded after native embedder crash ×2 — explicit INCOMPLETE, not a silent pass) |

Known flakes (documented, not hidden): torch/safetensors embedder load
intermittently aborts natively under memory pressure in long single-process
runs (passes on retry/isolation); PaddleOCR/VLM real smokes can fail under
extreme parallel-agent RAM contention and pass standalone.

## 21. Post-1.0 follow-up 13 - WhatsApp phone-to-PC control (own build, informed by Hermes Agent + OpenClaw)

The user asked for an own implementation combining the useful ideas from
Nous Research Hermes Agent and OpenClaw for phone -> PC control over WhatsApp,
with no own server. Both repos were shallow-cloned (MIT) outside this repo and
analysed read-only; reports are in `artifacts/hermes-analysis.md` and
`artifacts/openclaw-whatsapp-analysis.md` (gitignored). Their designs agree on
the architecture we built: a **linked-device Baileys sidecar** on the PC, a
strict allowlist pre-filter, no group approvals, a pairing/approval workflow,
and fail-closed token handling. Their pitfalls (pairing != privileges,
self-chat loops, reaction-approval spoofing, stale replay, LID identity
spoofing, secrets in logs, reconnect storms) are addressed in the security
plan and implementation.

### What was built

- **Node sidecar** `integrations/whatsapp-bridge/` (`@whiskeysockets/baileys
  7.2.3`, pinned lockfile): QR pairing (console + PNG at
  `artifacts/whatsapp/qr.png`), creds in `artifacts/whatsapp/auth`,
  allowlist pre-filter (exact digits-only E.164, empty = deny-all, self-chat
  opt-in only, groups opt-in only, `@lid`-only dropped, forwarded/quoted
  flagged as data), replay dedup (10 min / 1000 ids), body >4096 dropped,
  text-only (media dropped), loopback-only gateway URL
  (`http://127.0.0.1:8000/api/whatsapp/inbound` with Bearer token, fail-closed
  unless >=32-char `JARVIS_GATEWAY_TOKEN`, redirects rejected, 5 s timeout),
  exponential reconnect backoff with jitter + circuit breaker (10 failures
  in 10 min), kill switch `JARVIS_WHATSAPP_DISABLE=1`, hashed/truncated
  logging only (no bodies/numbers/QR/token), loopback control server
  `GET /status` / `POST /send` on 127.0.0.1:18082 with optional constant-time
  `JARVIS_WHATSAPP_BRIDGE_TOKEN` auth, graceful shutdown.
- **Python plugin** `whatsapp_bridge` (25th plugin, 3 tools: `whatsapp.status`,
  `whatsapp.send`, `whatsapp.inbound`; 131 plugin tools): fail-closed gateway
  token check, allowlist/groups/forwarded gates, `/help` `/status`
  `/schedules` `/memory` `/run` `/cancel`, free chat with recall but no tool
  access and memory persistence off by default, rate limit 10/min/sender,
  message-id dedup (600 s), 8-char Crockford base32 approval codes
  (`secrets.choice`, SHA-256 hash-only storage, 180 s TTL, single-use atomic
  consume, sender+chat+args-hash bound, max 1 pending/sender, burned after 5
  wrong attempts), never-via-WhatsApp denylist (plugin forge, Burp/security,
  desktop automation, clipboard, file trash/move, env/registry, autostart,
  any dangerous tool), body-free `SecurityAuditLog` audit.
- **Gateway route** `POST /api/whatsapp/inbound` (115th route): accepts the
  bridge payload (`from`, `chatId`, `text`, `messageId`, `forwarded`,
  `quoted`), never reads an `approved` flag from the wire, guarantees
  `{reply: string}`. Covered by the existing gateway bearer-token gate.
- **Config**: `configs/jarvis.yaml` `whatsapp:` section (enabled, empty
  `allow_from` = deny-all until owner sets their number), bridge token,
  limits; `configs/plugins.yaml` registers `whatsapp_bridge` (enabled,
  messaging, dangerous, require_approval).
- **Scripts**: `scripts/dev/start-whatsapp-bridge.ps1` (hidden launch, log
  redirection, PID file, env inheritance from Machine/User scopes) and
  `scripts/dev/stop-whatsapp-bridge.ps1`.
- **Tests**: `tests/unit/test_whatsapp_bridge_plugin.py` (61 tests: helper
  normalisation, code format, denylist, allowlist, token refusal, LID,
  groups, forwarded, denylist refusals, dangerous tier, code format/hash-only
  storage/TTL, end-to-end confirm + replay, expired, wrong sender/chat,
  burn-after-5, replacement, args tamper, cancel, rate limit, chat/no
  persist + opt-in persist, unavailable paths, audit minimisation, status/send
  MockTransport, server-side message-id dedup) and
  `tests/integration/test_whatsapp_inbound.py` (3 tests through the real app
  lifespan: 401 without bearer, `/help`, silent stranger deny, chat, denylist,
  approval round-trip executed once, fail-closed token refusal, 422, 503 when
  plugin missing).

### Verification (A-21)

| Check | Result |
|---|---|
| WhatsApp unit + integration | `test_whatsapp_bridge_plugin.py` (61) + `test_whatsapp_inbound.py` (3) + `test_gateway_auth.py` (10) = **74 passed** |
| Tests collected | **1202** (1111 unit + 91 integration; previously 1138) |
| Node bridge | `node --check bridge.mjs` clean; live boot: QR PNG (7.3 KB) generated at `artifacts/whatsapp/qr.png`, `/status` answers, gateway token configured true; fail-closed token refusal + kill-switch verified in earlier boot proof; control token live: no header -> 401 on `/status` and `/send`, with `Authorization: Bearer` -> 200 `/status` and 503 `not_connected` on `/send` (unpaired) |
| Service | `JARVISOneGateway` RUNNING with `JARVIS_GATEWAY_TOKEN` (system env), health OK 13/13, anonymous `/api/status` -> 401, anonymous `/api/whatsapp/inbound` -> 401 |
| Live gateway flow | With the final empty allowlist: bearer POST -> `{"reply":"","allowed":false,"decision":"blocked_not_allowlisted"}` + body-free audit row. With a temporary test number (reverted to `[]` afterwards): `/help`; `/run system.info {}` returned real host info; `/run whatsapp.send {...}` minted an 8-char code, `YES <code>` executed exactly once (honest bridge 401 error because the plugin had no bridge token while the bridge test token was set), replay of the same code was refused; `/run system.shell` refused; free chat via the real model router replied `PONG`; `whatsapp_audit.jsonl` rows contained hashed ids/lengths/approval-id only, never the body |
| Smoke | doctor 0 required failures, kernel 13/13, **25 plugins, 131 plugin tools, 115 routes** |

Operator pairing (owner action, no phone action was taken by the agent):
set `whatsapp.allow_from` in `configs/jarvis.yaml` (and
`JARVIS_WHATSAPP_ALLOW` env for the bridge), restart the gateway, start the
bridge with the provided script, scan `artifacts/whatsapp/qr.png` from the
bot account's phone (Settings -> Linked devices). Exact steps:
`integrations/whatsapp-bridge/README.md`.

Residual caveats (honest): the bridge has not been paired to a real WhatsApp
number by the agent (requires a phone scan); the linked-device approach uses
Baileys (unofficial WhatsApp Web protocol) which carries a ToS/ban risk for
the bot account - use a dedicated bot number; the local control API is
loopback-only but unprotected unless `JARVIS_WHATSAPP_BRIDGE_TOKEN` is set;
connection/creds persistence is per-user under `artifacts/whatsapp/` (move to
a non-synced directory with owner-only ACLs for production); no media or
reaction approvals in v1; cross-platform hardening remains a deferred wave.

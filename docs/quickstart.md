# Quick Start

JARVIS ONE is a local-first AI platform. Everything below works offline except
the optional Ollama probe and any model you choose to download yourself.

## 1. Prerequisites

| Requirement | Notes |
|---|---|
| Python **3.15** | Supported range: `>=3.10,<3.16`; Python 3.12 remains supported. |
| [uv](https://github.com/astral-sh/uv) | Recommended; the repo venv was built with it. |
| Ollama (optional) | Local model server. On this dev machine it is installed (`ollama.exe`), with models stored on D: via `OLLAMA_MODELS=D:\ollama-models`; `GET http://127.0.0.1:11434/api/tags` lists `qwen2.5:3b` and `jarvis doctor`'s Ollama check is green. |
| Docker (optional) | See [`docker/README.md`](../docker/README.md); not required. |

## 2. Install

From the repository root:

```powershell
uv venv --python 3.15 artifacts\venv
uv pip install -r requirements\core.txt -r requirements\dev.txt `
  --python artifacts\venv\Scripts\python.exe

# Optional feature sets
uv pip install -r requirements\voice.txt  --python artifacts\venv\Scripts\python.exe
uv pip install -r requirements\vision.txt --python artifacts\venv\Scripts\python.exe
```

```bash
# Linux / macOS
uv venv --python 3.15 artifacts/venv
uv pip install -r requirements/core.txt -r requirements/dev.txt --python artifacts/venv/bin/python
```

If you do not use `uv`, `python -m pip install -r requirements/core.txt` works
in any supported Python environment.

## 3. Verify

```powershell
artifacts\venv\Scripts\python.exe -m jarvis_one.cli.main doctor
```

Required checks must pass. Optional checks (voice extra, vision extra, CUDA,
Ollama, model weights) may fail: the matching plugin then reports
`available: false` instead of pretending to work.

A fast acceptance run:

```powershell
artifacts\venv\Scripts\python.exe -m jarvis_one.cli.main smoke
```

## 4. Run

```powershell
# Gateway + API + web console on http://127.0.0.1:8000
artifacts\venv\Scripts\python.exe -m jarvis_one.cli.main up

# Terminal shell (chat, memory commands)
artifacts\venv\Scripts\python.exe -m jarvis_one.cli.main chat

# Headless kernel boot / integration report
artifacts\venv\Scripts\python.exe -m jarvis_one
```

### Existing Chroma memory

Core runtime vector storage now uses SQLite WAL and `sqlite-vec`. If an
existing Chroma directory is present, run the migration tool under Python
3.12 (Chroma's ONNX Runtime dependency does not currently support Python 3.15).
Install the optional reader and stage the export:

```powershell
uv venv artifacts\migration-venv --python 3.12
uv pip install -r requirements\core.txt -r requirements\legacy-chroma.txt `
  --python artifacts\migration-venv\Scripts\python.exe
artifacts\migration-venv\Scripts\python.exe scripts\dev\migrate_chroma_sqlite_vec.py data\memory --discover
```

The source remains active during staging. Stop all writers before rerunning
with `--discover --activate --confirm-quiesced`; the exporter validates exact record and
vector checksums plus sampled recall before switching new processes to SQLite.
Repeat for every Chroma store directory. Preserve the Chroma files for rollback.

Open <http://127.0.0.1:8000/> for the built-in console. It is plain HTML, CSS
and JavaScript served by the gateway (`/ui/*`), so it needs no Node build. The
console exposes the backend picker, chat with per-turn availability and
degraded reasons, and a runtime panel for kernel, plugins, memory, automation
and Burp status. It never arms automation or enables Burp. `apps/web` is the
separate AVIS research visualiser, not the JARVIS chat UI.

With an editable install, the same commands are `jarvis doctor`, `jarvis up`,
`jarvis chat`, `jarvis status`, `jarvis smoke`, `jarvis backup`,
`jarvis restore`.

## 5. Enable a capability

Plugins are **disabled by default** unless they are safe and offline (AVIS
and `memory_rerank` are on — reranking also needs `memory.rerank_enabled:
true` in `configs/jarvis.yaml`, which ships on). Note the registry discovers
every plugin package; each plugin then enforces its own
`enabled`/approval gates in setup and tool handlers, and a
few (e.g. `system_os` read views, `vad`, `wake_word`) answer some tools
while disabled — check each plugin's status instead of assuming. Edit [`configs/plugins.yaml`](../configs/plugins.yaml):

```yaml
plugins:
  vision_yolo:
    enabled: true
  research_papers:
    enabled: true
  automation_desktop:
    enabled: false   # keep off until you need computer use
```

Then restart the gateway. A missing dependency or model does not crash the
kernel; that plugin simply reports why it is unavailable.

Model weights stay offline-first. Place them under `models/` (for example
`models/vision/yolov8n.pt`) or point a config `path` at a local directory.
Nothing is downloaded automatically.

### New local capabilities

Seven plugins were added after the Docker images were built. None adds a new
REST route — call them as tools (`rerank.*`, `vlm.*`, `stt_sherpa.*`,
`rfdetr.*`, `tts_qwen3.*`, `omniparser.*`, `document_paddleocr.*`) via the
registry/MCP. Reranking additionally runs
automatically inside memory recall (`POST /api/memory/recall`). Enable the
off-by-default ones in `configs/plugins.yaml` as above; each loads its
model lazily and reports `available: false` when its weights/runtime are
missing.

- **Memory reranking (`memory_rerank`, enabled by default).** Config lives
  in the `memory:` section of `configs/jarvis.yaml`: `rerank_enabled: true`
  (shipped on), `rerank_overfetch: 3`, and optional `rerank_top_n`,
  `rerank_model_path`/`rerank_model`, `rerank_allow_model_download`. The
  plugin itself also reads a `memory_rerank:` section / `JARVIS_RERANKER_MODEL`.
  Default local weights: `models/reranker/qwen3-reranker-0.6b` (fallback
  `models/reranker/bge-reranker-v2-m3`); downloads only if
  `allow_model_download` is set. If the model is unavailable, recall falls
  back to dense order (`rerank_applied: false`, score `None` — never faked).
- **Vision-language (`vision_vlm`, off).** `vlm.describe` / `vlm.ocr` /
  `vlm.status` over a base64 image, using Qwen3-VL-2B GGUF in
  `models/vision/qwen3-vl-2b` (`Qwen3VL-2B-Instruct-Q4_K_M.gguf` plus the
  `mmproj-Qwen3VL-2B-Instruct-F16.gguf` projector). Needs `llama-cpp-python`
  (`requirements/models.txt`); CPU inference by default.
- **sherpa-onnx STT (`stt_sherpa`, off).** `stt_sherpa.transcribe` /
  `stt_sherpa.status`; `sherpa-onnx` ships in `requirements/voice.txt`.
  Models auto-detect under `models/audio/sherpa/` in the order
  `parakeet-v3-patched` (int8), `parakeet-v3-float` (fp32), Moonshine base
  int8, Moonshine tiny int8 (override with `JARVIS_SHERPA_MODEL_DIR` or
  `stt_sherpa.model_dir`; `DISABLED-*` quarantine dirs are skipped).
  **Parakeet note (updated):** the Parakeet-TDT v3 exports abort in
  sherpa-onnx 2.0.4 on the *generic* transducer path (`vocab_size` missing
  from the decoder metadata — process abort), but they work through
  sherpa-onnx's NeMo transducer path: the plugin detects Parakeet models
  and loads them with `model_type="nemo_transducer"`, which reads
  `vocab_size`/`feat_dim` from the *encoder* metadata. Both the fp32 and
  int8 v3 exports transcribe correctly that way; `parakeet-v3-patched` is
  the preferred on-disk model (Moonshine remains the fallback).
- **RF-DETR detection (`vision_rfdetr`, off).** `rfdetr.detect` /
  `rfdetr.status` via ONNX Runtime only (no `rfdetr`/`torch` import at
  inference). Default weights: `models/vision/rf-detr-nano.onnx` (Nano,
  384×384) — see
  `src/jarvis_one/plugins/vision_rfdetr/README.md` to export your own.
- **Qwen3-TTS (`tts_qwen3`, off).** `tts_qwen3.synthesize` / `.status`.
  Weights in `models/audio/qwen3-tts` (talker GGUF + `mmproj`). The
  `llama-server` binary is searched under `D:\llama-server` (`vulkan\`
  first, then `cpu\`; override with `JARVIS_LLAMA_SERVER_EXE` or
  `tts_qwen3.llama_server_exe`). Lifecycle is plugin-spawned: `setup` and
  `tts_qwen3.status` start nothing; the first `synthesize` spawns
  `llama-server` on `127.0.0.1:18081` (default), waits for `/health`, reuses
  it for later calls, and `teardown` stops it — no separate service to run.
- **OmniParser GUI grounding (`vision_omniparser`, off).**
  `omniparser.ground` / `omniparser.status` over a base64 screenshot, using
  the OmniParser v2 icon detector (`icon_detect/model.pt`, Ultralytics
  `YOLO`) under `models/vision/omniparser/`. **Honest caveat:
  detector-only in this environment.** Its Florence-2 captioner checkpoint
  is a remote-code checkpoint that transformers 5.x cannot load (native
  processor/model paths fail or would silently mismatch weights; upstream
  remote code crashes on 5.x), so captions come back empty and labelled
  `caption_source: "unavailable"`, and no query match is claimed
  (`best_match: null`) without a caption signal. Boxes are real detector
  output; nothing is fabricated. See
  `src/jarvis_one/plugins/vision_omniparser/README.md`.
- **PaddleOCR-VL document parsing (`document_paddleocr`, off).**
  `document_paddleocr.parse` / `document_paddleocr.status` → Markdown plus
  ordered blocks. **Honest caveats:** it never imports `paddleocr` in the
  main process — it runs an isolated subprocess (`python -S`) against a
  separate pip `--target` env at `artifacts/paddle-env` with its own cache
  at `artifacts/paddle-cache` (~2.4 GB of weights downloaded on first
  parse; install commands are in `document_paddleocr.status`'s
  `install_hint` and the plugin README). CPU inference is slow by design:
  cold start incl. download ~775 s and ~190 s warm for one 1200×800 page on
  this machine, so the default subprocess timeout is 1800 s.

Containers follow the same rule as before: images built before these plugins
need a rebuild to include them, and a non-loopback container bind still
requires `JARVIS_GATEWAY_TOKEN` (see [`docker/README.md`](../docker/README.md) —
unchanged).

## 6. Talk to it

```powershell
# REST chat
curl.exe -X POST http://127.0.0.1:8000/api/chat `
  -H "Content-Type: application/json" `
  -d '{"message":"hello","session_id":"demo"}'
```

OpenAPI docs: <http://127.0.0.1:8000/docs>

Chat generates through the kernel model router. On this dev machine
Ollama is installed with its models on D: (`OLLAMA_MODELS=D:\ollama-models`,
`qwen2.5:3b` present per `/api/tags`), so `jarvis doctor` reports the
backend available out of the box. With no Ollama service and no
local model configured, the response is an explicit degraded message naming
each backend it tried; the turn is still stored in memory. Start Ollama
(`ollama serve`, then `ollama pull qwen2.5:3b` if the model is not listed
by `GET /api/tags`) or point `model_backends.legacy[].path` at a local
model directory to get real answers.

| Area | Routes |
|---|---|
| Console | `GET /`, `GET /ui/*` |
| Kernel | `GET /api/health`, `GET /api/status`, `GET /api/plugins` |
| Chat | `POST /api/chat`, `POST /api/chat/stream` |
| Memory | `POST /api/memory/remember`, `POST /api/memory/recall`, `GET /api/memory/profile` |
| Voice | `/api/tts/*`, `/api/stt/*`, `/api/wake_word/*`, `/api/vad/*` |
| Vision | `/api/vision/*` |
| Research | `/api/research/*` |
| Security | `/api/security/*` |
| Models | `/api/models/*` |
| Automation | `/api/automation/*` |

Memory embeddings load only from `models/jarvis/memory_embedder`. If that
directory is absent, the archival vector tier is disabled and reported as
`archival_vector: false`; set `memory.allow_model_download: true` to opt in to
downloading a model from Hugging Face.

## 7. Back up and restore

```powershell
jarvis backup                    # configs + data -> backups/jarvis-backup-*.zip
jarvis backup --no-corpus        # skip the paper corpus
jarvis restore backups\jarvis-backup-20261213-120000.zip --dry-run
jarvis restore backups\jarvis-backup-20261213-120000.zip --force
```

Backups exclude logs, caches and screenshots. Model weights are opt-in with
`--include-models`. Restore validates every archive member and refuses path
traversal or unexpected paths.

## 8. Desktop automation (optional, host-only)

1. Set `automation_desktop.enabled: true` in `configs/plugins.yaml`.
2. Keep `safe_mode: true` to simulate actions while you test.
3. Arm a bounded session, then act:

```powershell
curl.exe -X POST http://127.0.0.1:8000/api/automation/arm `
  -H "Content-Type: application/json" -d '{"approved":true,"max_steps":5}'

curl.exe -X POST http://127.0.0.1:8000/api/automation/act `
  -H "Content-Type: application/json" `
  -d '{"action":"launch","parameters":{"path":"notepad.exe"},"approved":true}'
```

`POST /api/automation/disarm` is the kill switch. Every action is audited to
`data/logs/automation_audit.jsonl`; typed text is recorded as a length, never
the content.

## 9. Validate the build

```powershell
# Full unit + integration suite (real gateway lifespan, lazy plugins)
artifacts\venv\Scripts\python.exe -m pytest -q

# Branch coverage, grouped; fails if platform+plugins+gateway < 55%
artifacts\venv\Scripts\python.exe scripts\dev\coverage_report.py

# Real-server gateway e2e (starts and stops its own server on port 8099)
artifacts\venv\Scripts\python.exe scripts\dev\test_gateway_e2e.py

# CLI smoke: doctor, kernel boot, plugin discovery, route table
artifacts\venv\Scripts\python.exe -m jarvis_one.cli.main smoke

# Static Docker/Compose validation (runs a real compose config when Docker is
# available natively or in WSL; does not claim a build)
artifacts\venv\Scripts\python.exe scripts\dev\validate_containers.py

# Real container acceptance (opt-in): builds + runs the core image for real
$env:JARVIS_ACCEPT_CONTAINERS = "1"
artifacts\venv\Scripts\python.exe scripts\acceptance\test_containers_real.py
```

Two acceptance tests need real services and are opt-in. Six opt-in scripts
under `scripts/acceptance/` cover real desktop input, Burp, system/OS,
forge+MCP, media (vision/Whisper), and containers. They skip cleanly when
the prerequisite is absent, and neither is part of the default suite:

```powershell
# Real Burp MCP: probe, list tools, scope allow/deny, approval gate
$env:JARVIS_BURP_MCP_URL = "http://127.0.0.1:9876/sse"
artifacts\venv\Scripts\python.exe scripts\acceptance\test_burp_real.py

# Real desktop input: launches its own Notepad window, types a marker, reads it
# back through the clipboard, then closes only that window
$env:JARVIS_ACCEPT_REAL_INPUT = "1"
artifacts\venv\Scripts\python.exe scripts\acceptance\test_desktop_real.py
```

The desktop acceptance test is Windows-only, requires `pywin32`/`pyautogui`,
and refuses to type unless its own newly created window is foreground. Run it
on an interactive desktop, not over a disconnected session. The core container
image is built and run-verified (`JARVIS_ACCEPT_CONTAINERS=1`); the static
validator checks structure plus a real `docker compose config`.

## 10. System / OS level

Read-only system views work with the plugins disabled; mutating actions need
`enabled: true` **and** `approved: true`, and are audited (payloads and typed
text are never logged — only lengths, hosts and `argv[0]`).

```powershell
# CLI (read-only, no kernel boot)
jarvis system info --json
jarvis system processes --limit 10
jarvis system apps                 # installed inventory
jarvis system apps --running       # open windows
jarvis system disks
jarvis system user

# Background gateway at logon (dry-run by default)
jarvis service status
jarvis service install             # prints the plan
jarvis service install --execute
jarvis service uninstall --execute
```

Per-user mechanisms, no elevation required: systemd `--user` unit on Linux,
launchd LaunchAgent on macOS, and on Windows a Scheduled Task with an HKCU
Run-key fallback when Task Scheduler denies creation to a non-elevated token
(which is what happens on this machine — verified live). A true Windows
Service is also implemented (`jarvis service install --winservice --execute`
from an elevated shell; `sc.exe`-registered `JARVISOneGateway` running the
same gateway) and was verified live on this machine: install → RUNNING →
healthy on :8000 → clean stop → restart. The per-user mechanisms remain the
default because they need no elevation.

API surface: `GET /api/system/{status,info,processes,process/{pid},disks,
network,user,apps/installed,apps/running,files,files/search,archive,autostart,startup-items,
services,wifi,logs,appearance,volume,power-scheme,users,monitor/status,
monitor/history,watcher/status,watcher/events}` and
`POST /api/system/{clipboard/read,clipboard/write,notify,open,launch,
terminate,shell,power,autostart/set,autostart/remove,files/copy,files/move,
files/mkdir,files/trash,archive/create,wallpaper,appearance/set,volume/set,media,registry/read,
env/set,monitor/sample,watcher/start,watcher/stop}`. Power actions are
dry-run unless `dry_run: false` **and** `confirm` equals the action name.
File operations are confined to the repo or user home; clipboard access is
not path-confined (it is approval-gated and audited by length only).
Note: the gateway is a loopback tool by default, with an *optional*
bearer-token layer — it is not unauthenticated-by-design and must not be
exposed as-is. Set `JARVIS_GATEWAY_TOKEN` (env wins) or
`gateway.auth_token` in `configs/jarvis.yaml` to a long random value
(never commit a real token); when a token is configured, `/api/*` (except
`/api/health`, kept open for healthchecks) plus `/docs` and `/openapi.json`
require `Authorization: Bearer <token>`, while the bundled console's static
files (`/`, `/ui/*`) stay open (its API calls still need the header). A
non-loopback bind with no token refuses to start. Independently, the
TrustedHost guard rejects requests whose `Host` header is not allowlisted
with 400 — loopback names (`127.0.0.1`, `localhost`, `::1`/`[::1]`,
`testserver`) by default, plus anything in `gateway.allowed_hosts` or the
`JARVIS_GATEWAY_ALLOWED_HOSTS` / `JARVIS__GATEWAY__ALLOWED_HOSTS` env vars
(a bare `*` is ignored so the guard cannot be silently disabled). Keep it
bound to `127.0.0.1` (the default) and never expose it to a network;
CORS is restricted to loopback origins, which is defence in depth, not a
substitute for not exposing the port. Backups (`jarvis backup`) are plain
ZIPs without encryption (a SHA-256 manifest is verified on restore) —
protect the backup files themselves.

The scheduler (`system_scheduler`, off by default) persists jobs to
`data/schedules.json` and runs them through the plugin registry:

```powershell
curl.exe -X POST http://127.0.0.1:8000/api/schedules `
  -H "Content-Type: application/json" `
  -d '{"name":"hourly-info","tool":"system.info","schedule":{"kind":"interval","seconds":3600},"approved":true}'
```

Only `safe`/`caution` tools can be scheduled — `dangerous` targets (shell,
power, launch, terminate) are refused at creation, so a stored approval can
never become an unattended licence. Intervals are capped at 60s–24h; daily
jobs use `HH:MM`; one-shot jobs take an ISO-8601 `at` and disable themselves
after firing. Real-host acceptance (info/processes/apps/clipboard round-trip
with restore/autostart round-trip/shell echo/scheduler run/notify):

```powershell
$env:JARVIS_ACCEPT_SYSTEM = "1"
artifacts\venv\Scripts\python.exe scripts\acceptance\test_system_real.py
```

File operations, personalization, and inventory all follow the same rule
(read views open, mutations gated + audited): copy/move/mkdir/archive with
`send2trash` for deletes (no permanent-delete tool exists), recursive
bounded search, wallpaper and dark/light appearance, volume media keys,
startup items, services, users, Wi-Fi/power-scheme status, log tailing,
gated registry reads, and Windows per-user env vars (values never audited).
Two background plugins round it out, both off by default:
`system_monitor` polls CPU/RAM/disk and can notify on threshold breaches,
and `system_watcher` records file events in watched folders
(`GET /api/system/watcher/events`).

Local GGUF models under `models/` are wired as the `gguf-local` backend
(`kind: gguf` entries in `model_backends.legacy`). Status distinguishes a
missing file from a missing `llama-cpp-python` runtime. On Windows the
PyPI source build fails without MSVC; install upstream's Vulkan wheel
instead (URL in `requirements/models.txt`) — verified here: the on-disk
Qwen2.5-1.5B GGUF generates real replies through `/api/chat` (CPU:
~40s first load, then seconds per token, so keep `max_tokens` small).

Round-2 read-only inventory: Bluetooth devices, displays, printers, GPU,
logged-on sessions, time-sync status, default apps, live connections
(state-filterable), and installed fonts (`/api/system/bluetooth|displays|
printers|gpu|sessions|time|default-apps|connections|fonts`), plus media
transport keys (`POST /api/system/media`, approval-gated). Windows volume
goes through CoreAudio via `pycaw` with media-key fallback.

## 11. Self-creation and MCP

`plugin_forge` is off by default. Enable it in `configs/plugins.yaml`
(`plugin_forge.enabled: true`), restart the gateway, then create plugins
through the API (see [`docs/plugin-authoring.md`](plugin-authoring.md#creating-plugins-with-the-forge)):
template scaffolds are instant; `llm` mode drafts code with the local
model router and puts it through the same AST scan + subprocess
validation, with automatic rollback on failure. Created plugins start
disabled — `POST /api/forge/enable` turns them on after review.
`GET /api/forge/audit` shows config/test drift; `/api/forge/sync-config`
repairs missing entries.

Every plugin tool is also served over MCP:

```powershell
jarvis mcp                                  # stdio (local MCP clients)
jarvis mcp --transport http --port 8765     # streamable HTTP on /mcp
$env:JARVIS_MCP_ALLOW_DANGEROUS = "1"       # opt-in: allow dangerous tools
jarvis mcp
```

Safe/caution tools run with exactly the arguments the MCP client sends
(plugin approval gates still apply — pass `approved: true` deliberately);
dangerous tools are refused unless the server opted in above.

The MCP server also ships an MCP Apps dashboard: the `mcp.dashboard`
tool carries `_meta.ui.resourceUri` pointing at the
`ui://jarvis/dashboard` resource (served as `text/html;profile=mcp-app`),
which UI-capable hosts render as a live status page. The HTML is generated
at read time from live registry state (plugin/tool counts and status), so
it never freezes at server-build time; clients without a UI renderer get
the same live counts as the tool's structured-text result instead.

```powershell
$env:JARVIS_ACCEPT_FORGE = "1"
artifacts\venv\Scripts\python.exe scripts\acceptance\test_forge_mcp_real.py
```

That acceptance run creates a real plugin, runs its generated tests,
calls it over MCP stdio, drafts another with the local GGUF model, and
removes everything afterwards. `forge.create_tests` can also generate a
smoke test for any existing plugin (rolled back if it fails) —
`tests/unit/test_system_monitor_plugin.py` in this repo was forged that
way and kept.

Real media check (on-disk YOLO weights + locally cached Whisper):

```powershell
$env:JARVIS_ACCEPT_MEDIA = "1"
artifacts\venv\Scripts\python.exe scripts\acceptance\test_media_real.py
```

## 12. WhatsApp phone control (optional, local only)

The PC is the server: a local Node/Baileys sidecar links a WhatsApp number as
a linked device (no VPS, no Cloud API webhook, no public port). Full operator
guide: [`integrations/whatsapp-bridge/README.md`](../integrations/whatsapp-bridge/README.md).

1. **Token (mandatory, fail-closed):** generate a >=32-char random token and
   set it as `JARVIS_GATEWAY_TOKEN` for the gateway (System env for the
   Windows service, or `gateway.auth_token` in `configs/jarvis.yaml`) and for
   the bridge. The plugin refuses inbound and the bridge refuses to POST when
   it is missing.
2. **Allowlist:** put your personal number (digits only, E.164 without `+`)
   in `configs/jarvis.yaml` under `whatsapp.allow_from` AND in the user
   environment variable `JARVIS_WHATSAPP_ALLOW` (the bridge pre-filter reads
   it). Empty allowlist = deny-all; strangers get no reply.
3. **(Recommended) dedicated bot number** with its own WhatsApp account; set
   `whatsapp.self_number` and `JARVIS_WHATSAPP_SELFCHAT` stays off. Self-chat
   on your personal account is unsupported by default (documented risks).
4. **Optional control-API secret:** set the same value in
   `JARVIS_WHATSAPP_BRIDGE_TOKEN` (bridge env) and `whatsapp.bridge_token`
   (gateway config) so local processes need the token for `GET /status` and
   `POST /send` on `127.0.0.1:18082`.
5. Restart the gateway, then start the bridge hidden:

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\dev\start-whatsapp-bridge.ps1
   Get-Content artifacts\whatsapp\bridge.log -Tail 10
   ```

   To auto-start the bridge at user logon, run an elevated PowerShell:
   `powershell -NoProfile -ExecutionPolicy Bypass -File scripts\dev\register-whatsapp-task.ps1`
   (removes with `schtasks.exe /Delete /TN "JARVIS WhatsApp Bridge" /F`).
   The bridge reads `JARVIS_GATEWAY_TOKEN`/`JARVIS_WHATSAPP_ALLOW` from the
   User or Machine environment at launch, so set them with `setx` before
   relying on the logon task.

6. On the **bot** phone: WhatsApp -> Settings -> Linked devices -> Link a
   device -> scan the QR (use `scripts\dev\show-whatsapp-qr.ps1` for an
   always-on-top auto-refreshing window instead of a stale screenshot;
   treat the QR as a credential; deleted after pairing). Verify:
   `curl.exe http://127.0.0.1:18082/status`.
7. From your personal phone DM the bot number:
   `/help`, `/status`, `/schedules`, `/memory <query>`,
   `/run system.info {}`; caution tools reply with a one-time code and you
   confirm with `YES <code>` within 3 minutes (`/cancel` discards).
   Free text is chat only (no tool access, not saved to long-term memory by
   default). Dangerous tools (shell/power/plugin forge/Burp/desktop
   automation/clipboard/file trash-move/env/registry/autostart) are refused
   on this channel.
8. **Revoke / stop:** phone Linked devices -> Log out (server-side
   revocation) *first*, then
   `scripts\dev\stop-whatsapp-bridge.ps1`, then delete
   `artifacts\whatsapp\auth`. Kill switch: `JARVIS_WHATSAPP_DISABLE=1` before
   starting the bridge makes it refuse connections and `/send` return 503.
   Audit trail: `data/logs/whatsapp_audit.jsonl` (hashed ids/lengths only).
   The bridge uses the unofficial Baileys linked-device protocol (ToS/ban
   risk) - use a dedicated bot number.

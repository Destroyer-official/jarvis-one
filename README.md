# JARVIS ONE

**One local-first AI platform built from eight separate projects** - chat,
voice, vision, research, desktop automation, and authorized security testing
sharing one kernel, one memory, and one plugin system.

> **Status:** `v1.0.0` (2026-12-13). All nine phases complete.
> See [`CHANGELOG.md`](CHANGELOG.md) and
> [`docs/architecture/master-plan.md`](docs/architecture/master-plan.md).

---

## Why this repo exists

The workspace grew into independent projects that could not talk to each other.
JARVIS ONE unifies them without deleting the originals:

| Original project | Role in JARVIS ONE |
|---|---|
| `legacy/personal_assistance/` (JARVIS) | **Kernel** - planner, memory, safety, local models, MCP |
| `apps/web/` | **AVIS research visualiser** (React; standalone, separate from the gateway console) |
| `legacy/agi/` | **Research + AVIS** verification engine |
| `integrations/burp/` | **Security plugin** via MCP (opt-in, authorized labs only) |
| `vendor/Spark-TTS/` | **Voice-cloning TTS** plugin (isolated Python 3.12 + CUDA service) |
| `src/jarvis_one/` | **Modern kernel** - platform, gateway, plugins, memory, CLI |

Original code is preserved under `legacy/` and `vendor/`; heavy assets live in
`archive/` and `models/` and are not tracked.

---

## Capabilities

| Area | What works | Default |
|---|---|---|
| Kernel | Plugin discovery (25 plugins, 131 plugin tools), lazy per-tool setup, events, safety levels | on |
| Gateway | FastAPI REST + WebSocket + SSE, built-in console at `/`, OpenAPI docs (115 routes) | on |
| Memory | Five-tier memory, 2,035 migrated turns, backup/restore; cross-encoder reranking (BM25+RRF fusion, then Qwen3-Reranker-0.6B) | on (rerank on; lazy, local weights) |
| Chat | Kernel router over local Ollama / legacy HF backends; streaming | on (needs a backend) |
| Voice | Whisper STT, sherpa-onnx STT, Kokoro TTS, Spark-TTS adapter, Qwen3-TTS (llama-server), wake word, VAD | off |
| Vision | YOLO and RF-DETR (ONNX) detection, OmniParser GUI-element boxes (detector-only; Florence captioner blocked by transformers 5.x), screenshot capture, image description incl. Qwen3-VL describe/OCR, PaddleOCR-VL document parsing (isolated env, slow CPU) | off |
| Research | AVIS verification, local paper index, deep web research | AVIS on; deep off |
| Security | Burp MCP client, scope allowlist, approval, audit | off |
| Models | Selectable Ollama / kernel / legacy HF / local GGUF backends | off |
| Automation | Arm/disarm, step budget, screenshots, window control | off |
| System | OS info, processes, disks, network, user files, file ops (copy/move/trash/archive), clipboard (gated), notifications, wallpaper/appearance/volume, app inventory; shell/launch/terminate/power/autostart gated | most reads on; mutations gated |
| Monitor / Watcher | Metrics polling with threshold alerts; folder file-event watching | off |
| Scheduler | Interval/daily/one-shot jobs that run safe and caution tools unattended (dangerous refused) | off |
| Messaging (WhatsApp) | Phone -> PC control over WhatsApp via a local Node/Baileys linked-device bridge (no server, no cloud hosting): allowlisted sender only, free chat cannot run tools, `/run` safe/caution tools gated by single-use approval codes, dangerous/forge/Burp/desktop tools refused, body-free audit; fail-closed without gateway token | plugin on (deny-all until `whatsapp.allow_from` + bridge pairing) |
| Self-create | Forge creates/validates/enables/removes new plugins (template, custom, or LLM-drafted); self-audit + config sync | off |
| MCP server | All plugin tools over MCP (`jarvis mcp`, stdio/HTTP) plus the MCP Apps dashboard (`mcp.dashboard` tool + `ui://jarvis/dashboard` resource, rendered at read time); dangerous tools refused unless explicitly opted in | on demand |

Every optional capability reports `available: false` with a concrete reason
when its dependency, model or service is missing. Nothing is downloaded
implicitly.

The seven newest plugins (`memory_rerank` — the only one enabled by default;
`vision_vlm`, `stt_sherpa`, `vision_rfdetr`, `tts_qwen3`,
`vision_omniparser`, `document_paddleocr` — off) are exposed
as plugin tools (`rerank.*`, `vlm.*`, `stt_sherpa.*`, `rfdetr.*`,
`tts_qwen3.*`, `omniparser.*`, `document_paddleocr.*`) via the registry/MCP;
reranking also runs inside memory recall. OmniParser grounding is
detector-only in this environment (its Florence-2 captioner is blocked by
transformers 5.x, so captions are empty and labelled unavailable), and
PaddleOCR-VL runs in an isolated `artifacts/paddle-env` subprocess with slow
CPU inference. The WhatsApp bridge (`whatsapp_bridge` plugin + local Node
sidecar under `integrations/whatsapp-bridge/`) adds one REST route
(`POST /api/whatsapp/inbound`); smoke reports 115 routes.

### Phone control over WhatsApp (no server)

The PC is the server: a local Baileys sidecar links a WhatsApp number as a
**linked device** (Settings -> Linked devices -> Link a device, QR scan) and
POSTs allowlisted inbound messages to `http://127.0.0.1:8000/api/whatsapp/inbound`
with the gateway bearer token. Replies return on WhatsApp. Setup, pairing,
environment variables, revocation and security model are in
[`integrations/whatsapp-bridge/README.md`](integrations/whatsapp-bridge/README.md).
Summary of the security posture:

- **Dedicated bot number recommended**; self-chat mode is off by default and
  carries documented risks.
- **Allowlist exact digits-only E.164** in both bridge (`JARVIS_WHATSAPP_ALLOW`)
  and gateway (`whatsapp.allow_from`); empty = deny-all, strangers get no reply.
- **Fail-closed**: bridge needs a >=32-char `JARVIS_GATEWAY_TOKEN`; the plugin
  refuses inbound when no gateway token is configured. Loopback bind only.
- **No action from chat**: free text is LLM chat with no tool access and no
  long-term memory persistence by default (`whatsapp.persist_chat: false`).
- **Commands**: `/help`, `/status`, `/schedules`, `/memory <q>`,
  `/run <tool.name> <json-args>`, `YES <code>` / `/approve <code>`, `/cancel`.
  Approval codes are 8-char Crockford base32, 180 s TTL, stored hash-only,
  single-use, sender+chat+args bound, burned after 5 wrong attempts.
- **Never via WhatsApp**: `plugin_forge.*`, Burp/security active calls,
  desktop automation, clipboard, file trash/move, env/registry writes,
  autostart, and any `dangerous` tool. Groups are dropped unless explicitly
  enabled and never honour approvals; forwarded/quoted messages are chat-only.
- **Audit**: `data/logs/whatsapp_audit.jsonl` via `SecurityAuditLog` with
  hashed sender/chat/message ids and lengths only — never message bodies.
- **Kill switches**: `JARVIS_WHATSAPP_DISABLE=1` (bridge refuses connection,
  `/send` 503), stop the bridge, or clear the allowlist. Revoke on the phone
  (Linked devices -> Log out) before deleting local auth.
- **Node sidecar hardening**: replay dedup, message-id server dedup, rate
  limit (10/min/sender), loopback control API with optional
  `JARVIS_WHATSAPP_BRIDGE_TOKEN`, reconnect backoff + circuit breaker,
  body-free logs. Start/stop scripts: `scripts/dev/start-whatsapp-bridge.ps1`
  and `scripts/dev/stop-whatsapp-bridge.ps1`.

---

## Quick start

```powershell
uv venv --python 3.12 artifacts\venv
uv pip install -r requirements\core.txt -r requirements\dev.txt `
  --python artifacts\venv\Scripts\python.exe

# optional feature sets
uv pip install -r requirements\voice.txt  --python artifacts\venv\Scripts\python.exe
uv pip install -r requirements\vision.txt --python artifacts\venv\Scripts\python.exe
```

```powershell
artifacts\venv\Scripts\python.exe -m jarvis_one.cli.main doctor   # environment check
artifacts\venv\Scripts\python.exe -m jarvis_one.cli.main up       # http://127.0.0.1:8000 (API + console)
artifacts\venv\Scripts\python.exe -m jarvis_one.cli.main chat     # terminal shell
artifacts\venv\Scripts\python.exe -m jarvis_one.cli.main smoke    # fast acceptance test
```

With an editable install (`uv pip install -e .`), use `jarvis doctor`,
`jarvis up`, `jarvis chat`, `jarvis status`, `jarvis smoke`, `jarvis backup`
and `jarvis restore`.

Full instructions: [`docs/quickstart.md`](docs/quickstart.md).
Docker: [`docker/README.md`](docker/README.md).

---

## Repository map

```
src/jarvis_one/
  agents/       model providers and LLM agent
  core/         kernel integration
  gateway/      FastAPI app, routes, state
  memory/       memory tiers
  platform/     plugin SDK, settings, events, voice, vision,
                chat backends, MCP client, audit, redaction, backup
  plugins/      tts_kokoro, tts_spark, tts_qwen3, stt_whisper, stt_sherpa,
                wake_word, vad, memory_rerank,
                vision_yolo, vision_vlm, vision_rfdetr, vision_omniparser,
                document_paddleocr,
                research_avis, research_papers, research_deep,
                security_burp, model_backends, automation_desktop,
                system_os, system_scheduler, system_monitor, system_watcher,
                whatsapp_bridge, plugin_forge
  safety/       policy engine
  skills/       desktop control and automation helpers
  tools/        tool registry
  cli/          `jarvis` commands and interactive shell
configs/        canonical runtime configuration
requirements/   split dependency sets (core, voice, vision, cloud, dev, spark, models)
tests/          unit, integration and e2e tests
docs/           plan, ADRs, phase reports, guides
docker/         Dockerfile and Compose notes
integrations/   Burp MCP extension + WhatsApp Baileys bridge sidecar
legacy/         original projects, preserved without import side effects
vendor/         third-party source (Spark-TTS)
archive/        frozen heavy assets (git-ignored)
```

---

## Tests

```powershell
artifacts\venv\Scripts\python.exe -m pytest tests -q
artifacts\venv\Scripts\python.exe scripts\dev\coverage_report.py
artifacts\venv\Scripts\python.exe scripts\dev\test_gateway_e2e.py
artifacts\venv\Scripts\python.exe scripts\dev\validate_containers.py
```

The e2e script starts a real gateway on port 8099 and exercises kernel,
chat, console, voice, vision, research, security, models, automation and
streaming routes. The integration tests also run the real app lifespan through
`TestClient`; the e2e script additionally proves the packaged server and HTTP
stack.

Coverage is measured with branch coverage and gated at 55% for
`platform` + `plugins` + `gateway` (currently 65.8% unit-suite measurement);
the overall 27.7% is
reported honestly because legacy modules still have thin tests.

Real desktop and Burp acceptance tests are opt-in; see
[`docs/quickstart.md`](docs/quickstart.md#9-validate-the-build).

Capability honesty notes: features always report `available: false` with a
reason when the host cannot do them. On the development machine there is no
Wi-Fi adapter (Wi-Fi reporting unavailable) and no activatable audio
endpoint (volume *read* unavailable; media-key control works when an output
device exists). The gateway binds loopback by default. An optional bearer
token (`JARVIS_GATEWAY_TOKEN` env, or `gateway.auth_token` in
`configs/jarvis.yaml`) gates `/api/*` (except `/api/health`) plus `/docs` and
`/openapi.json` when configured, and a non-loopback bind without a token
refuses to start. TrustedHost rejects non-allowlisted `Host` headers with
400 (loopback names by default; add hosts via `gateway.allowed_hosts` or
`JARVIS_GATEWAY_ALLOWED_HOSTS`), and CORS is limited to loopback origins —
never expose the port.

---

## Safety

- Local-first by default; cloud is opt-in and off.
- `caution` and `dangerous` tools require explicit approval.
- Desktop automation has a kill switch, hard step limits and safe-mode default.
- The Burp plugin is passive-first, scope-limited, audited and off by default.
- Camera and microphone are off unless explicitly started.
- Backups exclude logs, caches and screenshots; model weights are opt-in.

Read [`docs/security-policy.md`](docs/security-policy.md) before enabling
security or automation features.

---

## Documentation

| Document | Purpose |
|---|---|
| [`docs/quickstart.md`](docs/quickstart.md) | Install, verify, run, enable features |
| [`docs/architecture/master-plan.md`](docs/architecture/master-plan.md) | Architecture, phases, timeline, risks |
| [`docs/plugin-authoring.md`](docs/plugin-authoring.md) | Build and test a plugin |
| [`docs/security-policy.md`](docs/security-policy.md) | Safety levels, approval, audit |
| [`docs/troubleshooting.md`](docs/troubleshooting.md) | Common failures and fixes |
| [`docs/reports/phase-9.md`](docs/reports/phase-9.md) | Release report and known gaps |
| [`docs/adr/ADR-001-unified-architecture.md`](docs/adr/ADR-001-unified-architecture.md) | Kernel + plugin mesh decision |

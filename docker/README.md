# Docker

The container runs the same `jarvis_one` package as a local install. Feature
plugins are **not** enabled by an image: they still follow
`configs/plugins.yaml`.

**Images predate the wave-3 and newest plugins.** Builds made before
`memory_rerank`, `vision_vlm`, `stt_sherpa`, `vision_rfdetr`, `tts_qwen3`,
`vision_omniparser` and `document_paddleocr` existed do not
contain them (the Dockerfile copies `src/` at build time) — rebuild the
profile you use to pick them up (see Validation status). A rebuild brings
the new code (and, in the voice profile, `sherpa-onnx` via
`requirements/voice.txt`); runtime dependencies not in an image still report
`available: false` — e.g. `vision_vlm` needs `llama-cpp-python` (not in the
vision profile), `vision_rfdetr` needs `onnxruntime`, `tts_qwen3` a
reachable `llama-server` binary (`JARVIS_LLAMA_SERVER_EXE`),
`vision_omniparser` its detector weights in the `jarvis-models` volume
(Florence captions are detector-only anyway: blocked by transformers 5.x),
and `document_paddleocr` its isolated `artifacts/paddle-env` +
`artifacts/paddle-cache` runtime, which is **not** installed by any image
(slow CPU inference: ~190 s warm per page, ~775 s cold incl. download).
Weights still go in the `jarvis-models` volume; nothing is downloaded.

## Profiles

| Profile | Extras installed | Host port | Use |
|---|---|---:|---|
| `core` | `requirements/core.txt` | 8000 | Kernel, memory, chat, gateway |
| `voice` | `+ requirements/voice.txt` | 8001 | STT, wake word, VAD, Kokoro |
| `vision` | `+ requirements/vision.txt` | 8002 | YOLO object detection |
| `research` | core | 8003 | AVIS + local paper index |
| `security` | core (`mcp`) | 8004 | Burp MCP client (opt-in) |

```powershell
docker compose --profile core up --build
```

To enable a feature, edit `configs/plugins.yaml` on the host and restart:

```yaml
plugins:
  vision_yolo:
    enabled: true
```

## State

| Volume | Contents |
|---|---|
| `jarvis-data` | memory, DB, audit logs, screenshots |
| `jarvis-models` | local GGUF/HF/YOLO weights (populate yourself) |
| `jarvis-artifacts` | temporary build/test artifacts |
| `jarvis-backups` | `jarvis backup` output |

Models are never downloaded by the image. Copy weights into the volume:

```powershell
docker compose --profile core cp models/vision/yolov8n.pt core:/app/models/vision/yolov8n.pt
```

(Use `docker compose run --rm core ...` or `docker cp` for a running container.)

## Image size

The core set pulls `torch` transitively through `sentence-transformers`.
Installing the PyPI Linux wheel would add a multi-gigabyte CUDA stack that a
container never uses here, so the Dockerfile installs CPU-only `torch` from
`download.pytorch.org/whl/cpu` first (plus `torchaudio` for the voice profile
and `torchvision` for the vision profile, matched to the same index).
pip downloads use a BuildKit cache mount, so an interrupted build resumes
instead of starting over.

## Self-creation in containers

`configs/` is mounted read-only, so the plugin forge cannot register a new
plugin there. It reports this honestly (`"plugin config is not writable"`)
and rolls back the generated files instead of leaving them behind. To use
`forge.create` inside a container, mount configs read-write:

```powershell
# docker-compose.override.yml
services:
  core:
    volumes:
      - ./configs:/app/configs
```

Enabling a forged plugin still requires an explicit `forge.enable` (or a
config edit plus restart); generated code is never auto-enabled.

## Desktop automation

Desktop automation is **host-only**. A container has no access to your Windows
desktop, so `automation_desktop` is intentionally absent from these profiles.
Run JARVIS ONE natively when you need computer use.

## Validation status

Validated here: Dockerfile/Compose structure, a real `docker compose config`,
and real builds + runs of the `core`, `vision` and `voice` images against the
Docker engine in WSL (`scripts/acceptance/test_containers_real.py`,
`JARVIS_ACCEPT_CONTAINERS=1`): each answers `/api/health`, core also serves
the console, and voice/vision imports (torch CPU family, cv2, ultralytics,
faster-whisper, kokoro-onnx, sounddevice, onnxruntime) were verified in-image.
The `research` and `security` profiles reuse the core image/dependency set
and were validated by `compose config` plus the static checker, not built as
separate images this round. Those builds also predate the wave-3 and newest
plugins (`memory_rerank`, `vision_vlm`, `stt_sherpa`, `vision_rfdetr`,
`tts_qwen3`, `vision_omniparser`, `document_paddleocr`),
so they are **not** in the existing images — run
`docker compose --profile <profile> up --build` to rebuild with them.
(2026-12-15: the WSL distro that hosted the engine was deleted by owner
decision to reclaim C: space — JARVIS native does not need it. To restore
Docker (~15 min), run the recreate tooling from the repo root:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\dev\recreate-wsl-docker.ps1
```

It does disk-space preflight (the distro VHDX grows on the install drive;
warns below 40 GB free, and `-InstallLocation D:\WSL\Ubuntu-24.04` puts the
VHDX on D: instead — the script checks `wsl --help` and maps it to the
supported `--location` flag), installs Ubuntu-24.04 with `--no-launch`, then
stops so you can do the one-time interactive first launch
(`wsl -d Ubuntu-24.04`, create a UNIX user and password). Re-run the same
command: it verifies systemd as PID 1, then runs
`scripts/dev/setup-docker-in-wsl.sh` inside the distro (idempotent
`docker.io` + `docker-compose-v2` install, service enabled, your user added
to the `docker` group, `docker version` + hello-world verified). Set
`JARVIS_GATEWAY_TOKEN` before `up` (see below); your first
`docker compose build` repopulates the image cache. When you no longer need
Docker, `wsl --unregister Ubuntu-24.04` in PowerShell reclaims the space
again.)

**Auth token required in containers.** Images bind `0.0.0.0`, and the gateway
refuses a non-loopback bind without a token. Set one before `up`:
`$env:JARVIS_GATEWAY_TOKEN = "<long random token>"` (PowerShell) or
`export JARVIS_GATEWAY_TOKEN=...` (shell); compose passes it through.
API clients then send `Authorization: Bearer <token>` (`/api/health` stays
open for healthchecks; `/docs` and `/openapi.json` are gated too when a
token is set). Generate one with
`python -c "import secrets; print(secrets.token_urlsafe(32))"`.
Separately, the TrustedHost guard rejects non-allowlisted `Host` headers
with 400: loopback names pass by default, so reach the container as
`localhost:<port>`; for any other hostname set `gateway.allowed_hosts` in
`configs/jarvis.yaml` or `JARVIS_GATEWAY_ALLOWED_HOSTS` (comma-separated;
a bare `*` is ignored).

The voice profile also installs `openwakeword` with `--no-deps` (its
`libportaudio2`/`espeak-ng` apt deps ship in every profile): its
`tflite-runtime` dependency has no CPython 3.12 wheels, and the plugin only
uses the ONNX inference framework.

A static checker is available for the parts that do not need an engine:

```powershell
artifacts\venv\Scripts\python.exe scripts\dev\validate_containers.py
```

It validates Dockerfile structure, Compose profiles/ports/volumes/healthchecks,
non-root user, CPU-torch install order, no baked model weights, no privileged
services, and Linux-safe requirement markers. It runs `docker compose config`
when Docker is present (natively or in WSL) and explicitly notes when the CLI
is missing. Passing it does **not** prove the images build or start — the
acceptance test above does that.

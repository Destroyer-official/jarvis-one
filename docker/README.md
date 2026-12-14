# Docker

The container runs the same `jarvis_one` package as a local install. Feature
plugins are **not** enabled by an image: they still follow
`configs/plugins.yaml`.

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
container never uses here, so the Dockerfile installs CPU-only
`torch`/`torchvision`/`torchaudio` from `download.pytorch.org/whl/cpu` first.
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
and a real core-image build + run against the Docker engine in WSL
(`scripts/acceptance/test_containers_real.py`, `JARVIS_ACCEPT_CONTAINERS=1`):
the container answers `/api/health` and serves the console. The `voice` and
`vision` profiles share the same Dockerfile and build path but were not built
in this round.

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

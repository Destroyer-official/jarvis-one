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

## Desktop automation

Desktop automation is **host-only**. A container has no access to your Windows
desktop, so `automation_desktop` is intentionally absent from these profiles.
Run JARVIS ONE natively when you need computer use.

## Not validated in this environment

Docker Desktop is not installed on the development machine, so the image and
Compose file were not built or run here. They are written against the same
`requirements/*.txt` files that the native environment uses, but treat the
first `docker compose build` as a validation step.

A static checker is available for the parts that do not need an engine:

```powershell
artifacts\venv\Scripts\python.exe scripts\dev\validate_containers.py
```

It validates Dockerfile structure, Compose profiles/ports/volumes/healthchecks,
non-root user, no baked model weights, no privileged services, and Linux-safe
requirement markers. It runs `docker compose config` when Docker is present and
explicitly notes when the CLI is missing. Passing it does **not** prove the
images build or start.

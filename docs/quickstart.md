# Quick Start

JARVIS ONE is a local-first AI platform. Everything below works offline except
the optional Ollama probe and any model you choose to download yourself.

## 1. Prerequisites

| Requirement | Notes |
|---|---|
| Python **3.12** | `>=3.10,<3.13`. Do **not** use 3.15. |
| [uv](https://github.com/astral-sh/uv) | Recommended; the repo venv was built with it. |
| Ollama (optional) | Local model server. |
| Docker (optional) | See [`docker/README.md`](../docker/README.md); not required. |

## 2. Install

From the repository root:

```powershell
uv venv --python 3.12 artifacts\venv
uv pip install -r requirements\core.txt -r requirements\dev.txt `
  --python artifacts\venv\Scripts\python.exe

# Optional feature sets
uv pip install -r requirements\voice.txt  --python artifacts\venv\Scripts\python.exe
uv pip install -r requirements\vision.txt --python artifacts\venv\Scripts\python.exe
```

```bash
# Linux / macOS
uv venv --python 3.12 artifacts/venv
uv pip install -r requirements/core.txt -r requirements/dev.txt --python artifacts/venv/bin/python
```

If you do not use `uv`, `python -m pip install -r requirements/core.txt` works
in any Python 3.12 environment.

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
# Gateway + API + web UI on http://127.0.0.1:8000
artifacts\venv\Scripts\python.exe -m jarvis_one.cli.main up

# Terminal shell (chat, memory commands)
artifacts\venv\Scripts\python.exe -m jarvis_one.cli.main chat

# Headless kernel boot / integration report
artifacts\venv\Scripts\python.exe -m jarvis_one
```

With an editable install, the same commands are `jarvis doctor`, `jarvis up`,
`jarvis chat`, `jarvis status`, `jarvis smoke`, `jarvis backup`,
`jarvis restore`.

## 5. Enable a capability

Plugins are **disabled by default** unless they are safe and offline (AVIS is
on). Edit [`configs/plugins.yaml`](../configs/plugins.yaml):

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

## 6. Talk to it

```powershell
# REST chat
curl.exe -X POST http://127.0.0.1:8000/api/chat `
  -H "Content-Type: application/json" `
  -d '{"message":"hello","session_id":"demo"}'
```

OpenAPI docs: <http://127.0.0.1:8000/docs>

Chat generates through the kernel model router. With no Ollama service and no
local model configured, the response is an explicit degraded message naming
each backend it tried; the turn is still stored in memory. Start Ollama
(`ollama pull qwen2.5:3b`) or point `model_backends.legacy[].path` at a local
model directory to get real answers.

| Area | Routes |
|---|---|
| Kernel | `GET /api/health`, `GET /api/status`, `GET /api/plugins` |
| Chat | `POST /api/chat`, `POST /api/chat/stream` |
| Memory | `POST /api/memory/remember`, `POST /api/memory/recall`, `GET /api/memory/profile` |
| Voice | `/api/tts/*`, `/api/stt/*`, `/api/wake_word/*`, `/api/vad/*` |
| Vision | `/api/vision/*` |
| Research | `/api/research/*` |
| Security | `/api/security/*` |

Memory embeddings load only from `models/jarvis/memory_embedder`. If that
directory is absent, the archival vector tier is disabled and reported as
`archival_vector: false`; set `memory.allow_model_download: true` to opt in to
downloading a model from Hugging Face.
| Models | `/api/models/*` |
| Automation | `/api/automation/*` |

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

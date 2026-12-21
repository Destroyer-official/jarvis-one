# Troubleshooting

## Python and installation

**`ModuleNotFoundError: No module named 'jarvis_one'`**
Run from the repository root with `src` on the path, or install editable:
`uv pip install -e . -r requirements/core.txt -r requirements/dev.txt`.
The documented commands use `artifacts\venv\Scripts\python.exe -m jarvis_one...`
from the repo root.

**`No module named pip` in the venv**
The venv was created with `uv` and has no bundled pip. Use
`uv pip install --python artifacts\venv\Scripts\python.exe ...`.

**Legacy Chroma store is unavailable on Python 3.15**
The core vector backend is `sqlite-vec`; Chroma is only an optional migration
reader. Use a Python 3.12 migration environment for Chroma, whose ONNX Runtime
dependency does not currently have Python 3.15 wheels. Stage the export with
`scripts\dev\migrate_chroma_sqlite_vec.py`, stop all writers, then activate
with `--discover --activate --confirm-quiesced`. Do not delete the source
Chroma files until the SQLite store has been verified in normal use.

**`llama-cpp-python` build errors**
It needs CMake and a C++ compiler on Windows. It is intentionally excluded
from `requirements/core.txt`; install it from `requirements/models.txt` only
when you need local GGUF inference.

## Models and services

**A plugin says `available: false`**
Read the `reason` field. Typical causes: optional package missing, model
directory absent, model service not running. Nothing is downloaded implicitly.

**Ollama is unreachable**
Start Ollama and pull a model (`ollama pull qwen2.5:3b`), or set
`model_backends.ollama.host`. `jarvis doctor` probes `/api/tags`.

**Legacy chat backends are unavailable**
Point `model_backends.legacy[].path` at a local Hugging Face model directory.
Only local directories are loaded (`local_files_only=True`).

**Vision weights are missing**
Place `yolov8n.pt` in `models/vision/` or set the path in `configs/models.yaml`.
`vision.auto_download` stays `false` by default.

## Gateway and ports

**Port 8000 is in use**
Change `gateway.port` in `configs/jarvis.yaml`, or
`JARVIS__GATEWAY__PORT=9000`.

**`/api/...` returns 503**
The owning plugin failed setup or is disabled. Check
`GET /api/plugins` and the gateway log for the exact error.

**Web UI cannot reach the API**
The gateway binds `127.0.0.1` by default. CORS is closed unless origins are
listed in `gateway.cors_origins`.

## Platform-specific

**`pywin32` / `pywinauto` fails to install on Linux/macOS**
They are Windows-only and now carry `sys_platform == "win32"` markers. Desktop
automation is Windows-only; the rest of the kernel runs everywhere.

**Desktop automation does nothing**
Check in order: plugin enabled, `automation.arm` approved, `safe_mode` (true
simulates actions), remaining step budget, then `automation.status`.

**No microphone / audio device**
Voice is optional. Install `requirements/voice.txt`, confirm the OS input
device, and start the mic explicitly. A missing device disables voice tools,
not the kernel.

## Tests and checks

```powershell
artifacts\venv\Scripts\python.exe -m pytest tests -q
artifacts\venv\Scripts\python.exe -m jarvis_one.cli.main doctor
artifacts\venv\Scripts\python.exe -m jarvis_one.cli.main smoke
```

**Gateway e2e script**
`scripts\dev\test_gateway_e2e.py` starts a real server on port 8099. Stop any
process already bound to that port first.

**Docker**
Docker Desktop is not required for a native install. The compose profiles were
not built in the development environment; see
[`docker/README.md`](../docker/README.md) and treat the first build as a
validation step.

## Reset

```powershell
jarvis backup                     # keep a copy first
jarvis restore <archive> --force  # restore configs + data
```

To start memory fresh, stop the gateway and move `data/memory`, `data/db` and
`data/storage` aside. Do not delete them while the gateway is running.

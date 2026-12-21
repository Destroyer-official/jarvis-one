# Dependency Layout

Python: **3.15 recommended** (`>=3.10,<3.16`). Python 3.12 remains supported.
The core stack uses `sqlite-vec`, whose platform wheel supports Python 3.15.
Existing Chroma data must be migrated before removing the optional legacy
Chroma dependency. Run the legacy exporter under Python 3.12; Chroma's
`onnxruntime` dependency does not currently have Python 3.15 wheels.

## Environments

| File | Purpose | Notes |
|---|---|---|
| `core.txt` | Kernel, memory, tools, MCP, gateway | Required to boot JARVIS ONE; includes `sqlite-vec` |
| `legacy-chroma.txt` | Chroma compatibility during migration | Optional; install under Python 3.12 while legacy stores remain |
| `voice.txt` | STT, wake word, VAD, Kokoro TTS | Replace `onnxruntime` with `onnxruntime-gpu` on NVIDIA |
| `vision.txt` | YOLO object detection | `ultralytics` + OpenCV |
| `spark.txt` | Spark-TTS voice cloning | **Separate Python 3.12 + CUDA environment only** |
| `cloud.txt` | OpenAI / Groq / Anthropic / Gemini / Ollama clients | Optional; local-first default |
| `dev.txt` | Tests, lint, formatting | Development only |

## Suggested setup (Phase 1)

```powershell
uv python install 3.15
uv venv --python 3.15
uv pip install -r requirements/core.txt -r requirements/dev.txt

# Optional feature sets
uv pip install -r requirements/voice.txt
uv pip install -r requirements/vision.txt
uv pip install -r requirements/cloud.txt

# Spark-TTS runs in its own environment
uv venv artifacts\spark-venv --python 3.12
uv pip install --python artifacts\spark-venv\Scripts\python.exe -r requirements\spark.txt
```

## Why split?

- **Conflict isolation.** Spark-TTS pins `torch==2.5.1` and `numpy==2.2.3`;
  the core stack may need different versions.
- **Download size.** Vision and voice add hundreds of MB; the kernel should
  boot without them.
- **Graceful degradation.** Missing optional packages disable a plugin, not
  the whole platform.

> Phase 1 will convert these into PEP 621 optional-dependency groups and a
> `uv.lock`. These files remain the human-readable install contract.

## Migrating an existing memory store

Install the optional reader dependency, then run the exporter first in staging
mode. Staging preserves the source and does not change the active backend:

```powershell
uv python install 3.12
uv venv artifacts\migration-venv --python 3.12
uv pip install -r requirements\core.txt -r requirements\legacy-chroma.txt `
  --python artifacts\migration-venv\Scripts\python.exe
artifacts\migration-venv\Scripts\python.exe scripts\dev\migrate_chroma_sqlite_vec.py data\memory --discover
```

Repeat for each directory containing a Chroma `chroma.sqlite3`. Review the
counts, exact SHA-256 checks, and recall@10 results. Stop every process writing
to the relevant store before the final export and activation:

```powershell
artifacts\migration-venv\Scripts\python.exe scripts\dev\migrate_chroma_sqlite_vec.py data\memory --discover `
  --activate --confirm-quiesced
```

The exporter refuses activation unless all rows and vectors match exactly and
sampled recall meets the configured threshold. Keep the Chroma directories
unchanged as rollback copies until SQLite operation has been verified.

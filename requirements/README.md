# Dependency Layout

Python: **3.12 recommended** (`>=3.10,<3.13`). Do not use the machine-wide
Python 3.15 — PyTorch and most of this stack do not publish wheels for it yet.

## Environments

| File | Purpose | Notes |
|---|---|---|
| `core.txt` | Kernel, memory, tools, MCP, gateway | Required to boot JARVIS ONE |
| `voice.txt` | STT, wake word, VAD, Kokoro TTS | Replace `onnxruntime` with `onnxruntime-gpu` on NVIDIA |
| `vision.txt` | YOLO object detection | `ultralytics` + OpenCV |
| `spark.txt` | Spark-TTS voice cloning | **Separate Python 3.12 + CUDA environment only** |
| `cloud.txt` | OpenAI / Groq / Anthropic / Gemini / Ollama clients | Optional; local-first default |
| `dev.txt` | Tests, lint, formatting | Development only |

## Suggested setup (Phase 1)

```powershell
uv python install 3.12
uv venv --python 3.12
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

# JARVIS ONE

Local-first autonomous AI platform combining multi-SLM orchestration (`llama-swap` + `llama-server`), five-tier shared memory (`MemoryAPI`), self-creating/self-upgrading plugins (`plugin_forge`), desktop OS & vision automation, multilingual voice routing, deep research, and WhatsApp Phone-to-PC control — behind one FastAPI gateway + Tactical HUD (`http://127.0.0.1:8000/`) and MCP server (`jarvis mcp`).

---

## Architecture Overview (Shared-Brain Multi-SLM Design)

JARVIS ONE avoids giant monolithic models by coordinating small domain specialists through **one shared memory & blackboard layer**:

1. **Serving Plane (`configs/llama-swap.yaml` -> `127.0.0.1:8080/v1`)**
   - Always-hot micro-models (`ttl: 0`): `gguf-fast` (triage/greetings/translation) and `gguf-lfm` (hybrid talk + strict JSON tool routing).
   - Swappable specialists via `matrix` coexistence rules (`ttl: 180-300`): `gguf-coder` / `gguf-thinker` (`MiniCPM5-2B`), `gguf-brain` / `gguf-local` (`Qwen3.5-4B`), `vision_vlm` (`LFM3-VL-2B`), and `reranker` (`Qwen3-Reranker-0.6B-Q8_0`).
2. **Reflex Plane (CPU ONNX Runtime / CTranslate2)**
   - Voice: `tts_kokoro` (EN TTS), `stt_sherpa` (`moonshine-base-en-int8`), `stt_indic` (`indic-conformer-600m-multilingual-onnx` for Hindi/Bengali/Indic), `stt_whisper` (`faster-whisper-large-v3-turbo-int8`, lazy eviction-wired), `vad` (Silero v5).
   - Vision: `yolo26n`, `rf-detr-nano.onnx`, `OmniParser-v2.0` (`icon_detect`), plus optional isolated `document_paddleocr`.
3. **Shared Brain & Orchestrator (`src/jarvis_one/platform/`)**
   - **`MemoryAPI`** ([memory_api.py](src/jarvis_one/platform/memory_api.py)): 5-tier store (Working TTL RAM, Episodic SQLite + ChromaDB, Semantic SQLite facts, Archival ChromaDB vectors, and JSON `KnowledgeGraph`). Supports default session isolation and `cross_session=True` historical recall across Web, CLI, and WhatsApp.
   - **`WorklistOrchestrator`** ([orchestrator.py](src/jarvis_one/platform/orchestrator.py)): plans structured worklists, maintains per-run shared `blackboard` state across tool/agent calls (`agent.think`, `agent.code`, `agent.verify`, `agent.collaborate`), heals failed tool arguments, replans adaptively, and clears history safely via `POST /api/chat/clear` or WhatsApp `/clear`.
   - **`PluginForge`** ([plugin_forge.py](src/jarvis_one/platform/plugin_forge.py)): scaffolds (`forge.create`) and safely upgrades (`forge.upgrade`) custom plugins using AST allowlist scanning, isolated subprocess validation, and automatic rollback on failure. All 26 shipped built-in plugins are protected.

---

## Verified Model Roster (Ungated, Dec 2026)

Model weights are **not** stored in Git (`models/` and `artifacts/` are gitignored). Every repo below is verified public (`gated: false`) in [`configs/model_manifest.json`](configs/model_manifest.json):

| Slot / Plugin | Source Repository & File(s) | Target Path | Purpose |
| --- | --- | --- | --- |
| `gguf-fast` | `openbmb/MiniCPM5-1B-GGUF` (`MiniCPM5-1B-Q4_K_M.gguf`) | `models/jarvis/fast/` | Ultra-fast triage, greetings, simple chat |
| `gguf-lfm` | `LiquidAI/LFM3-1.7B-GGUF` (`LFM3-1.7B-QAD-Q4_0.gguf`) | `models/jarvis/fast/` | Fast hybrid chat & JSON tool routing |
| `gguf-coder` / `gguf-thinker` | `openbmb/MiniCPM5-2B-GGUF` (`MiniCPM5-2B-Q4_K_M.gguf`) | `models/jarvis/coder/` | Code generation, debugging & reasoning |
| `gguf-brain` / `gguf-local` | `unsloth/Qwen3.5-4B-GGUF` (`Qwen3.5-4B-Q4_K_M.gguf`) | `models/jarvis/brain/` | Master worklist planner & general chat |
| `vision_vlm` | `LiquidAI/LFM3-VL-2B-GGUF` (`LFM3-VL-2B-QAD-Q4_0.gguf` + `mmproj-LFM3-VL-2B-Q8_0.gguf`) | `models/vision/lfm3-vl-2b/` | Screen UI understanding & dense OCR |
| `reranker` | `ggml-org/Qwen3-Reranker-0.6B-Q8_0-GGUF` + `Qwen/Qwen3-Reranker-0.6B` | `models/reranker/` | `/v1/rerank` & CPU fallback reranker |
| `memory_embedder` | `nomic-ai/nomic-embed-text-v1.5` | `models/jarvis/memory_embedder/` | 768-dim ChromaDB embeddings |
| `tts_kokoro` | `thewh1teagle/kokoro-onnx` `model-files-v1.0` (`kokoro-v1.0.int8.onnx` + `voices-v1.0.bin`) | `models/jarvis/voice/` | Offline neural TTS |
| `stt_sherpa` | `csukuangfj/sherpa-onnx-moonshine-base-en-int8` | `models/audio/sherpa/sherpa-onnx-moonshine-base-en-int8/` | Primary English STT |
| `stt_indic` | `manasdutta04/indic-conformer-600m-multilingual-onnx` | `models/audio/indic_conformer/` | Hindi / Bengali / Indic STT |
| `stt_whisper` | `Zoont/faster-whisper-large-v3-turbo-int8-ct2` | `models/audio/whisper/large-v3-turbo-int8/` | Multilingual / LID fallback STT |
| `vision_yolo` | `ultralytics/assets` `v8.4.0` (`yolo26n.pt`) | `models/vision/yolo26n.pt` | Fast 80-class detector |
| `vision_omniparser` | `microsoft/OmniParser-v2.0` (`icon_detect/*`) | `models/vision/omniparser/` | GUI widget box detector |

---

## Setup & Running

### 1. Codex Cloud / Linux Setup
```bash
bash scripts/setup/setup_cloud.sh                 # core + dev test environment (no model downloads)
# Optional: download verified models into models/
python3 scripts/setup/download_models.py --profile minimal   # gguf-fast + gguf-lfm + nomic-embedder
python3 scripts/setup/download_models.py --profile standard  # core LLM + VLM + voice + vision
python3 scripts/setup/download_models.py --profile full      # complete specialist fleet
python3 scripts/setup/download_models.py --verify            # verify local files
```

### 2. Local Inference (`llama-swap` + `llama-server`)
Update the binary path in [`configs/llama-swap.yaml`](configs/llama-swap.yaml) if needed and run:
- Windows interactive desktop mode (recommended for GPU Vulkan + GUI tools):
  ```powershell
  .\scripts\dev\start-jarvis.ps1
  ```
- Direct gateway + CLI:
  ```bash
  PYTHONPATH=src python -m jarvis_one.cli.main up --profile assistant
  PYTHONPATH=src python -m jarvis_one.platform.mcp_server --transport stdio
  ```

### 3. Tests & Static Checks
```bash
python -m compileall -q src tests
PYTHONPATH=src pytest -q tests
```
All unit/integration tests degrade cleanly or mock/skip when model weights are absent so CI and Codex Cloud sandboxes stay fast and deterministic.

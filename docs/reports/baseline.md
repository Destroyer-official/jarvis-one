# Baseline Audit — Phase 0

Generated: `2026-12-12T14:51:41.140723+00:00`

## Interpreter

- Python: **3.15.2**
- Executable: `D:\program_software\sdks\Python315\python.exe`
- Platform: `win32`

## Code inventory

| Project | Python files | Lines | Parsed OK |
|---|---:|---:|---:|
| `personal_assistance/src` | 132 | 63,009 | 132 |
| `apps` | 18 | 4,133 | 18 |
| `src` | 4 | 198 | 4 |
| `scripts` | 15 | 2,984 | 15 |
| `AGI/AVIS` | 10 | 1,862 | 10 |
| `AGI/retry_automation` | 15 | 1,620 | 15 |
| `burp_ai` | 0 | 0 | 0 |
| `tts/Spark-TTS` | 27 | 5,650 | 27 |

## Syntax errors

_None found._

## Unresolved first-party imports (`src.*`)

These imports point at modules that no longer exist on disk. They are the main reason `FinalSystemIntegration` silently reports a partial system.

### `personal_assistance/src`

| Missing module | Referenced from |
|---|---|
| `agents.autonomous_executor.enhanced_safety_filter` | `personal_assistance\src\safety\safety_integration.py` |
| `core.afl_system` | `personal_assistance\src\agents\prompt_editor_agent.py` |
| `core.enums` | `personal_assistance\src\agents\agent_factory.py`<br>`personal_assistance\src\agents\manager_agent.py`<br>`personal_assistance\src\agents\worker_agents.py`<br>… +2 more |
| `core.model_coordinator` | `personal_assistance\src\agents\agent_factory.py` |
| `core.model_loader` | `personal_assistance\src\agents\worker_agents.py` |
| `core.models` | `personal_assistance\src\agents\agent_factory.py`<br>`personal_assistance\src\agents\manager_agent.py`<br>`personal_assistance\src\agents\worker_agents.py`<br>… +4 more |
| `src.core.agentic_loop_orchestrator` | `personal_assistance\src\core\jarvis.py` |
| `src.core.autonomous_communication` | `personal_assistance\src\core\final_integration.py` |
| `src.core.autonomous_core` | `personal_assistance\src\core\final_integration.py`<br>`personal_assistance\src\core\jarvis.py` |
| `src.core.autonomous_task_queue` | `personal_assistance\src\core\final_integration.py` |
| `src.core.content_creator` | `personal_assistance\src\core\final_integration.py` |
| `src.core.decision_engine` | `personal_assistance\src\core\final_integration.py` |
| `src.core.environmental_monitor` | `personal_assistance\src\core\final_integration.py` |
| `src.core.information_capture` | `personal_assistance\src\core\final_integration.py` |
| `src.core.omniscient_access` | `personal_assistance\src\core\final_integration.py` |
| `src.core.pattern_learner` | `personal_assistance\src\core\final_integration.py` |
| `src.core.predictive_execution` | `personal_assistance\src\core\final_integration.py` |
| `src.core.self_deployment` | `personal_assistance\src\core\final_integration.py` |
| `src.core.task_takeover` | `personal_assistance\src\core\final_integration.py` |
| `src.memory.persistence_manager` | `personal_assistance\src\core\final_integration.py` |
| `src.safety.security_stealth` | `personal_assistance\src\core\final_integration.py` |
| `src.safety.system_domination` | `personal_assistance\src\core\final_integration.py` |

## Third-party imports

| Package | Import sites | Installed in this interpreter |
|---|---:|:---:|
| `torch` | 73 | **no** |
| `transformers` | 38 | **no** |
| `numpy` | 20 | yes |
| `psutil` | 13 | yes |
| `pyautogui` | 9 | **no** |
| `requests` | 8 | yes |
| `PIL` | 7 | yes |
| `mcp` | 7 | **no** |
| `soundfile` | 7 | **no** |
| `rich` | 7 | yes |
| `tensorrt_llm` | 7 | **no** |
| `llama_cpp` | 5 | yes |
| `tqdm` | 5 | yes |
| `sentence_transformers` | 5 | **no** |
| `pynput` | 5 | **no** |
| `einops` | 5 | **no** |
| `bs4` | 4 | yes |
| `cryptography` | 4 | yes |
| `sounddevice` | 4 | **no** |
| `peft` | 4 | **no** |
| `scapy` | 4 | **no** |
| `chromadb` | 3 | **no** |
| `datasets` | 3 | **no** |
| `bitsandbytes` | 3 | **no** |
| `tritonclient` | 3 | **no** |
| `triton_python_backend_utils` | 3 | **no** |
| `errors_20260117_20260118_20260126` | 2 | **no** |
| `docx` | 2 | **no** |
| `huggingface_hub` | 2 | yes |
| `watchdog` | 2 | **no** |
| `pydantic` | 2 | yes |
| `win32api` | 2 | yes |
| `win32con` | 2 | yes |
| `mss` | 2 | **no** |
| `faiss` | 2 | **no** |
| `TTS` | 2 | **no** |
| `cv2` | 2 | yes |
| `aiohttp` | 2 | yes |
| `app_utils` | 2 | **no** |
| `scipy` | 2 | yes |
| `pypdf` | 1 | **no** |
| `ddgs` | 1 | yes |
| `duckduckgo_search` | 1 | yes |
| `textblob` | 1 | **no** |
| `spacy` | 1 | **no** |
| `win32serviceutil` | 1 | yes |
| `win32service` | 1 | yes |
| `win32security` | 1 | yes |
| `ntsecuritycon` | 1 | yes |
| `send2trash` | 1 | yes |
| `win32com` | 1 | yes |
| `PyPDF2` | 1 | **no** |
| `win32gui` | 1 | yes |
| `win32process` | 1 | yes |
| `arxiv` | 1 | **no** |
| `github` | 1 | **no** |
| `playwright` | 1 | **no** |
| `faster_whisper` | 1 | **no** |
| `kokoro_onnx` | 1 | **no** |
| `openwakeword` | 1 | **no** |
| `sklearn` | 1 | **no** |
| `trl` | 1 | **no** |
| `ctransformers` | 1 | **no** |
| `ultralytics` | 1 | **no** |
| `pywinauto` | 1 | **no** |
| `tokenizers` | 1 | **no** |
| `llm_utils` | 1 | **no** |
| `gradio` | 1 | **no** |
| `soxr` | 1 | **no** |
| `torchaudio` | 1 | **no** |
| `omegaconf` | 1 | **no** |
| `einx` | 1 | **no** |
| `packaging` | 1 | yes |

> `no` means the package is not importable from the current `python`. The old `personal_assistance/jarvis_env` targets a missing Python 3.10, so a fresh environment is required before runtime validation.

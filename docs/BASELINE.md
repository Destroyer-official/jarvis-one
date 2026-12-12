# Baseline Audit — Phase 0

Generated: `2026-12-12T15:14:46.566842+00:00`

## Interpreter

- Python: **3.15.2**
- Executable: `D:\program_software\sdks\Python315\python.exe`
- Platform: `win32`

## Code inventory

| Project | Python files | Lines | Parsed OK |
|---|---:|---:|---:|
| `src/jarvis_one` | 163 | 65,908 | 163 |
| `scripts` | 3 | 375 | 3 |
| `integrations` | 0 | 0 | 0 |

## Syntax errors

_None found._

## Unresolved first-party imports (`src.*`)

These imports point at modules that no longer exist on disk. They are the main reason `FinalSystemIntegration` silently reports a partial system.

### `src/jarvis_one`

| Missing module | Referenced from |
|---|---|
| `jarvis_one.agents.autonomous_executor.enhanced_safety_filter` | `src\jarvis_one\safety\safety_integration.py` |
| `jarvis_one.core.afl_system` | `src\jarvis_one\agents\prompt_editor_agent.py` |
| `jarvis_one.core.agentic_loop_orchestrator` | `src\jarvis_one\core\jarvis.py` |
| `jarvis_one.core.autonomous_communication` | `src\jarvis_one\core\final_integration.py` |
| `jarvis_one.core.autonomous_core` | `src\jarvis_one\core\final_integration.py`<br>`src\jarvis_one\core\jarvis.py` |
| `jarvis_one.core.autonomous_evolution_activator` | `src\jarvis_one\__main__.py` |
| `jarvis_one.core.autonomous_task_queue` | `src\jarvis_one\core\final_integration.py` |
| `jarvis_one.core.content_creator` | `src\jarvis_one\core\final_integration.py` |
| `jarvis_one.core.decision_engine` | `src\jarvis_one\core\final_integration.py` |
| `jarvis_one.core.enums` | `src\jarvis_one\agents\agent_factory.py`<br>`src\jarvis_one\agents\manager_agent.py`<br>`src\jarvis_one\agents\worker_agents.py`<br>… +2 more |
| `jarvis_one.core.environmental_monitor` | `src\jarvis_one\core\final_integration.py` |
| `jarvis_one.core.information_capture` | `src\jarvis_one\core\final_integration.py` |
| `jarvis_one.core.model_coordinator` | `src\jarvis_one\agents\agent_factory.py` |
| `jarvis_one.core.model_loader` | `src\jarvis_one\agents\worker_agents.py` |
| `jarvis_one.core.models` | `src\jarvis_one\agents\agent_factory.py`<br>`src\jarvis_one\agents\manager_agent.py`<br>`src\jarvis_one\agents\worker_agents.py`<br>… +4 more |
| `jarvis_one.core.omniscient_access` | `src\jarvis_one\core\final_integration.py` |
| `jarvis_one.core.pattern_learner` | `src\jarvis_one\core\final_integration.py` |
| `jarvis_one.core.predictive_execution` | `src\jarvis_one\core\final_integration.py` |
| `jarvis_one.core.self_deployment` | `src\jarvis_one\core\final_integration.py` |
| `jarvis_one.core.task_takeover` | `src\jarvis_one\core\final_integration.py` |
| `jarvis_one.memory.persistence_manager` | `src\jarvis_one\core\final_integration.py` |
| `jarvis_one.safety.security_stealth` | `src\jarvis_one\core\final_integration.py` |
| `jarvis_one.safety.system_domination` | `src\jarvis_one\core\final_integration.py` |

## Third-party imports

| Package | Import sites | Installed in this interpreter |
|---|---:|:---:|
| `AVIS` | 13 | **no** |
| `psutil` | 11 | yes |
| `numpy` | 10 | yes |
| `mcp` | 7 | **no** |
| `rich` | 7 | yes |
| `requests` | 6 | yes |
| `torch` | 5 | **no** |
| `tqdm` | 4 | yes |
| `llama_cpp` | 4 | yes |
| `bs4` | 4 | yes |
| `sentence_transformers` | 4 | **no** |
| `cryptography` | 4 | yes |
| `pyautogui` | 4 | **no** |
| `sounddevice` | 4 | **no** |
| `chromadb` | 3 | **no** |
| `PIL` | 3 | yes |
| `errors_20260117_20260118_20260126` | 2 | **no** |
| `docx` | 2 | **no** |
| `watchdog` | 2 | **no** |
| `pydantic` | 2 | yes |
| `transformers` | 2 | **no** |
| `win32api` | 2 | yes |
| `win32con` | 2 | yes |
| `mss` | 2 | **no** |
| `soundfile` | 2 | **no** |
| `pypdf` | 1 | **no** |
| `huggingface_hub` | 1 | yes |
| `ddgs` | 1 | yes |
| `duckduckgo_search` | 1 | yes |
| `textblob` | 1 | **no** |
| `spacy` | 1 | **no** |
| `faiss` | 1 | **no** |
| `yaml` | 1 | yes |
| `pywinauto` | 1 | **no** |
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
| `scipy` | 1 | yes |

> `no` means the package is not importable from the current `python`. The old `personal_assistance/jarvis_env` targets a missing Python 3.10, so a fresh environment is required before runtime validation.

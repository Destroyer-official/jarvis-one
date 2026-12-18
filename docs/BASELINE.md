# Baseline Audit — Phase 0

Generated: `2026-12-17T11:22:40.422264+00:00`

## Interpreter

- Python: **3.12.16**
- Executable: `D:\code\Side_projects\ai\artifacts\venv\Scripts\python.exe`
- Platform: `win32`

## Code inventory

| Project | Python files | Lines | Parsed OK |
|---|---:|---:|---:|
| `src/jarvis_one` | 235 | 95,807 | 235 |
| `scripts` | 25 | 5,664 | 25 |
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

### `scripts`

| Missing module | Referenced from |
|---|---|
| `jarvis_one.core.errors` | `scripts\dev\migrations\migrate_memory.py` |
| `jarvis_one.core.final_integration` | `scripts\dev\test_kernel_boot.py` |
| `jarvis_one.gateway` | `scripts\dev\check_routes.py` |
| `jarvis_one.gateway.app` | `scripts\dev\check_routes.py`<br>`scripts\dev\dump_routes.py`<br>`scripts\dev\test_gateway_endpoints.py`<br>… +1 more |
| `jarvis_one.platform` | `scripts\acceptance\test_forge_mcp_real.py`<br>`scripts\acceptance\test_system_real.py` |
| `jarvis_one.platform.chat_backends` | `scripts\acceptance\test_research_wave_real.py`<br>`scripts\acceptance\test_system_real.py`<br>`scripts\eval\run_eval.py`<br>… +1 more |
| `jarvis_one.platform.events` | `scripts\acceptance\test_burp_real.py`<br>`scripts\acceptance\test_desktop_real.py`<br>`scripts\acceptance\test_forge_mcp_real.py`<br>… +4 more |
| `jarvis_one.platform.mcp_client` | `scripts\dev\test_mcp_sse_client.py` |
| `jarvis_one.platform.mcp_server` | `scripts\dev\mcp_sse_fixture_server.py` |
| `jarvis_one.platform.memory_api` | `scripts\acceptance\test_research_wave_real.py`<br>`scripts\dev\migrations\migrate_memory.py`<br>`scripts\eval\run_eval.py` |
| `jarvis_one.platform.model_router` | `scripts\acceptance\test_forge_mcp_real.py` |
| `jarvis_one.platform.paths` | `scripts\dev\migrations\migrate_memory.py` |
| `jarvis_one.platform.plugin` | `scripts\acceptance\test_burp_real.py`<br>`scripts\acceptance\test_desktop_real.py`<br>`scripts\acceptance\test_forge_mcp_real.py`<br>… +4 more |
| `jarvis_one.platform.registry` | `scripts\acceptance\test_forge_mcp_real.py`<br>`scripts\acceptance\test_system_real.py` |
| `jarvis_one.platform.settings` | `scripts\acceptance\test_forge_mcp_real.py` |
| `jarvis_one.platform.voice` | `scripts\eval\run_eval.py` |
| `jarvis_one.plugins.automation_desktop.plugin` | `scripts\acceptance\test_desktop_real.py` |
| `jarvis_one.plugins.memory_rerank.plugin` | `scripts\eval\run_eval.py` |
| `jarvis_one.plugins.plugin_forge.plugin` | `scripts\acceptance\test_forge_mcp_real.py` |
| `jarvis_one.plugins.security_burp.plugin` | `scripts\acceptance\test_burp_real.py` |
| `jarvis_one.plugins.stt_sherpa.plugin` | `scripts\acceptance\test_research_wave_real.py`<br>`scripts\eval\run_eval.py` |
| `jarvis_one.plugins.stt_whisper.plugin` | `scripts\acceptance\test_media_real.py`<br>`scripts\eval\run_eval.py` |
| `jarvis_one.plugins.system_monitor.plugin` | `scripts\acceptance\test_system_real.py` |
| `jarvis_one.plugins.system_os.plugin` | `scripts\acceptance\test_system_real.py` |
| `jarvis_one.plugins.system_scheduler.plugin` | `scripts\acceptance\test_system_real.py` |
| `jarvis_one.plugins.system_watcher.plugin` | `scripts\acceptance\test_system_real.py` |
| `jarvis_one.plugins.tts_qwen3.plugin` | `scripts\acceptance\test_research_wave_real.py` |
| `jarvis_one.plugins.vision_rfdetr.plugin` | `scripts\acceptance\test_research_wave_real.py` |
| `jarvis_one.plugins.vision_vlm.plugin` | `scripts\acceptance\test_research_wave_real.py` |
| `jarvis_one.plugins.vision_yolo.plugin` | `scripts\acceptance\test_media_real.py` |

## Third-party imports

| Package | Import sites | Installed in this interpreter |
|---|---:|:---:|
| `mcp` | 26 | yes |
| `numpy` | 25 | yes |
| `yaml` | 16 | yes |
| `psutil` | 14 | yes |
| `torch` | 14 | yes |
| `PIL` | 13 | yes |
| `llama_cpp` | 10 | yes |
| `fastapi` | 10 | yes |
| `sounddevice` | 8 | yes |
| `uvicorn` | 7 | yes |
| `transformers` | 7 | yes |
| `rich` | 7 | yes |
| `requests` | 6 | yes |
| `httpx` | 6 | yes |
| `win32gui` | 6 | yes |
| `bs4` | 4 | yes |
| `watchdog` | 4 | yes |
| `win32process` | 4 | yes |
| `win32clipboard` | 4 | yes |
| `cryptography` | 4 | yes |
| `pyautogui` | 4 | yes |
| `soundfile` | 4 | yes |
| `openwakeword` | 4 | yes |
| `pydantic` | 3 | yes |
| `chromadb` | 3 | yes |
| `win32api` | 3 | yes |
| `torchaudio` | 3 | yes |
| `cv2` | 3 | yes |
| `errors_20260117_20260118_20260126` | 2 | **no** |
| `pypdf` | 2 | yes |
| `docx` | 2 | yes |
| `tqdm` | 2 | yes |
| `sentence_transformers` | 2 | yes |
| `send2trash` | 2 | yes |
| `pywinauto` | 2 | yes |
| `win32con` | 2 | yes |
| `mss` | 2 | yes |
| `PyPDF2` | 2 | **no** |
| `faster_whisper` | 2 | yes |
| `kokoro_onnx` | 2 | yes |
| `sherpa_onnx` | 2 | yes |
| `ultralytics` | 2 | yes |
| `huggingface_hub` | 1 | yes |
| `ddgs` | 1 | yes |
| `duckduckgo_search` | 1 | **no** |
| `textblob` | 1 | **no** |
| `starlette` | 1 | yes |
| `spacy` | 1 | **no** |
| `faiss` | 1 | **no** |
| `pycaw` | 1 | yes |
| `win32net` | 1 | yes |
| `win32print` | 1 | yes |
| `win32serviceutil` | 1 | yes |
| `win32service` | 1 | yes |
| `win32security` | 1 | yes |
| `ntsecuritycon` | 1 | yes |
| `win32com` | 1 | yes |
| `arxiv` | 1 | yes |
| `github` | 1 | yes |
| `playwright` | 1 | yes |
| `paddleocr` | 1 | **no** |
| `onnx` | 1 | yes |
| `onnxruntime` | 1 | yes |
| `scipy` | 1 | yes |

> `no` means the package is not importable from the current `python`. The old `personal_assistance/jarvis_env` targets a missing Python 3.10, so a fresh environment is required before runtime validation.

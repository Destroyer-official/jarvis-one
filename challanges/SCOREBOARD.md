# JARVIS ONE — Challanges Scoreboard (1 → 20)

| Challange | Verdict | Latency | Route | Tools | Verification |
| :--- | :---: | :---: | :--- | :--- | :--- |
| `challange_1` | **PASS** | `20.87s` | `gguf-lfm/gguf-lfm` | `(none)` | `{"ok": true, "checks": {"http_200": true, "completed": true, "zero_tools": true, "has_name": true, "has_lang":` |
| `challange_2` | **PASS** | `0.23s` | `deterministic/fast-path` | `system.info` | `{"ok": true, "checks": {"http_200": true, "completed": true, "has_cpu": true, "has_ram": true, "has_c_drive": ` |
| `challange_3` | **PASS** | `0.16s` | `deterministic/inventory` | `system.apps_installed` | `{"ok": true, "checks": {"http_200": true, "completed": true, "used_inventory": true, "no_launch_tool": true, "` |
| `challange_4` | **PASS** | `100.15s` | `gguf-lfm/gguf-lfm` | `system.file_edit, system.file_write` | `{"ok": true, "checks": {"http_200": true, "completed": true, "file_exists": true, "three_lines": true, "has_al` |
| `challange_5` | **PASS** | `1.15s` | `deterministic/fast-path` | `system.info, system.processes` | `{"ok": true, "checks": {"http_200": true, "completed": true, "numeric_cpu": true, "numeric_ram": true, "top_3_` |
| `challange_6` | **PASS** | `36.83s` | `gguf-coder/gguf-coder` | `exec_python` | `{"ok": true, "checks": {"http_200": true, "completed": true, "file_exists": true, "valid_json": true, "error_c` |
| `challange_7` | **PASS** | `70.93s` | `deterministic/fast-path` | `exec_python, system.shell` | `{"ok": true, "checks": {"http_200": true, "completed": true, "binary_exists": true, "version_ok": true, "funct` |
| `challange_8` | **PASS** | `50.11s` | `deterministic/research-fast-path` | `research.deep_run` | `{"ok": true, "checks": {"http_200": true, "completed": true, "mentions_hnsw": true, "mentions_ivf": true, "at_` |
| `challange_9` | **PASS** | `32.17s` | `gguf-coder/gguf-coder` | `system.file_write, system.shell` | `{"ok": true, "checks": {"http_200": true, "completed": true, "script_exists": true, "valid_ast": true, "has_al` |
| `challange_10` | **PASS** | `50.54s` | `gguf-coder/gguf-coder` | `system.file_write, system.file_write, system.file_write, system.shell` | `{"ok": true, "checks": {"http_200": true, "completed": true, "module_exists": true, "tests_exist": true, "pyte` |
| `challange_11` | **PASS** | `2.45s` | `llama-swap/embedder+reranker+MemoryAPI` | `embedder.embeddings, reranker.rerank, memory.lifecycle` | `{"ok": true, "checks": {"embed_768": true, "cos_margin": true, "rerank_top1": true, "memory_remember": true, "` |
| `challange_12` | **PASS** | `90.58s` | `llama-swap/vision_vlm` | `vlm.ocr, vlm.describe` | `{"ok": true, "checks": {"ocr_available": true, "desc_available": true, "ocr_exact_token": true, "desc_nonempty` |
| `challange_13` | **PASS** | `18.51s` | `onnx+pt/yolo26n+rfdetr+omniparser` | `yolo.detect, rfdetr.detect, omniparser.ground` | `{"ok": true, "checks": {"shot_captured": true, "yolo_available": true, "rfdetr_available": true, "omni_availab` |
| `challange_14` | **FAIL** | `106.55s` | `Hyperdrive+PreAct/gguf-local` | `hyperdrive.notepad, hyperdrive.calc_compile, preact.replay` | `{"ok": false, "checks": {"notepad_typed": false, "calc1_5535": false, "calc2_5535": false, "replay_zero_llm": ` |
| `challange_15` | **PASS** | `106.66s` | `gguf-local/gguf-local` | `code_graph.trace` | `{"ok": true, "checks": {"has_routes_py": true, "has_orchestrator_py": true, "has_agent_run": true, "has_workli` |
| `challange_16` | **PASS** | `135.87s` | `llama-swap/5-gguf-relay` | `model.gguf-fast, model.gguf-lfm, model.gguf-thinker, model.gguf-coder, model.gguf-brain` | `{"ok": true, "checks": {"fast_nonempty": true, "lfm_chose_python": true, "thinker_got_71": true, "coder_rc_0":` |
| `challange_17` | **PASS** | `5.75s` | `playwright/chromium` | `playwright.navigate, playwright.extract, playwright.screenshot` | `{"ok": true, "checks": {"headings_ge_5": true, "import_json_ge_3": true, "desktop_1440x900": true, "mobile_390` |
| `challange_18` | **PASS** | `69.81s` | `deterministic/research-fast-path` | `research.deep_run, security.ssrf, security.quarantine` | `{"ok": true, "checks": {"completed": true, "mentions_wal": true, "mentions_journal": true, "urls_ge_1": true, ` |
| `challange_19` | **PASS** | `42.88s` | `plugin_forge/gguf-coder` | `forge.ast_scan, forge.create` | `{"ok": true, "checks": {"ast_blocks_eval": true, "ast_blocks_rm": true, "forge_ok": true, "validation_ok": tru` |
| `challange_20` | **FAIL** | `153.28s` | `None/None` | `(none)` | `{"ok": false, "checks": {"edited_to_prod": false, "sha256_undo_exact": false, "pytest_rc_0": false, "region_to` |

**Score: 18 / 20 PASS**

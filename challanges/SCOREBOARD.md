# JARVIS ONE — Challanges Scoreboard (1 → 10)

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

**Score: 10 / 10 PASS**

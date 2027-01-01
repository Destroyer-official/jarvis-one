# JARVIS ONE — Root-Cause Analysis of All Failures & Partials (Prompts 1–210)

**Scope:** Forensic audit of every **FAIL** and **PARTIAL** across **Suites 1–14 (Prompts 1–210)** in [report.md](file:///d:/code/Side_projects/ai/report.md), plus the `v3.3.1` and `v3.4.2` live regression re-tests.  
**Raw Telemetry Summary (212 JSONL records across Suites 1–14):**
- `wall_timeout_s` (flat 120s/180s/240s harness cap): **70** (Suites 2–10)
- `raw_json_leak` (`{"ok": true, ...}` returned as final text): **18** (Suites 2–6, pre-`v3.3.1`)
- `idle_timeout_s` (120s/150s SSE idle before `v3.4.2` `: keepalive` & 300s `ReadTimeout`): **12** (Suites 11–14)
- `unified_agent_error` (`httpx.ReadTimeout` / crash): **7** (`#67, #68, #70, #84, #144, #166, #167`)
- `exception` (socket `timed out`): **6** (Suites 8–9)
- `masc_drift` (`repeated identical call`): **3** (`#90, #157, #207`)
- `max_timeout_s` (`600s` ceiling): **2** (`#178, #191`)

---

## Master Root-Cause Taxonomy (12 Root Causes)

### RC-1: Ryzen 3 3200G / Vega 8 Decode Bandwidth Saturation + Flat 180s/240s Timeouts
- **Affected Prompts:** `#48, #51–#55, #61, #63–#66, #69, #71, #80–#83, #85–#89, #99–#101, #103–#105, #107–#111, #113–#121, #126–#139, #142–#143, #145–#150`
- **Why It Happened:**
  1. `Qwen3.5-4B-Q4_K_M` (4.7B total params, 248K vocab head) decodes at `~1.3–10.7 tok/s` on Vega 8 iGPU + DDR4 UMA when competing with IDE/Chrome (`82.3%` host RAM). For example, `#141` had `0` tools and `0` reasoning tokens, yet took `182.4s` for `181` words.
  2. Any 3–6 turn coding, `forge_skill`, `browser`, or `deliberate` task physically required `200–450s`, so flat `180s`/`240s` timeouts killed tasks mid-progress.
- **Status:** **PARTIALLY FIXED** (`suite_runner.py` switched to idle-progress timeout + `v3.4.2` `: keepalive`; **Suites 11–14** jumped from `19.3%` to `53.3%` PASS). Still open for heavy `deliberate` (`model_council` / `self_council`) and 8+ turn loops (`#165, #197, #198` still hit `420s`).
- **Permanent Fix Needed:**
  - Cap `deliberate` (`deep_think` / `self_council` / `model_council`) to `max_tokens=384` per persona and `max_rounds=2` so councils finish in `< 90s`.
  - Use `gguf-coder` (`MiniCPM5-2B`, `17–36 tok/s`) or tighter `max_tokens=640` on intermediate tool-planning turns.

---

### RC-2: Over-Eager Tool Routing & Cold-Start Anomaly (Pre-`v3.3.1`)
- **Affected Prompts:** `#1 (cold), #3, #4, #5, #6, #8, #9, #10, #11, #12, #13, #14, #15`
- **Why It Happened:**
  1. Cold `#1 ("hello")` took `72.15s` and opened `https://www.google.com` because `SOUL.md` did not strictly forbid tools on pure chat/arithmetic/riddles.
  2. `Qwen3.5-4B` escalated pure chat/math (`#5, #6, #8, #10–#15`) to `codemode`, `web_search`, and `deliberate(deep_think)`.
- **Status:** **FIXED in `v3.3.1`** (`SOUL.md` Zero-Tool Restraint). Verified in `eval_v331_regression.py`: `#1` (`1.51s`), `#4`, `#5`, `#8`, `#10` all ran with `tools=[]` and `0` Chromium launched.

---

### RC-3: Raw Tool JSON Leaks & ANSI Escape Pollution (Pre-`v3.3.1`)
- **Affected Prompts:** `#19, #21, #23, #24, #25, #27, #29, #30, #32, #33, #42, #44, #46, #72, #73, #74, #76, #79`
- **Why It Happened:**
  1. When `UnifiedAgent` hit `max_turns` or `dup_streak >= 2` and the fallback LLM call returned empty text, `unified_agent.py` fell back directly to `last_ok_preview` (the raw `{"ok": true, "stdout": "..."}` tool JSON).
  2. PowerShell (`pwsh 7`) emitted ANSI color codes (`\x1b[32;1m...`) in `stdout`.
- **Status:** **FIXED in `v3.3.1`** (`_strip_ansi`, `_looks_like_raw_tool_json`, `_synthesize_final_prose`). Verified `0` raw JSON leaks across `#19, #21, #30` in `v3.3.1` and across Suites 8–14.

---

### RC-4: PowerShell Parameter / Cmdlet Hallucinations & Empty-Stdout Loops
- **Affected Prompts:** `#19, #20, #23, #25, #27, #29, #30, #42, #44, #163`
- **Why It Happened:**
  1. `#19`: Model queried `Get-Volume | Where-Object {$_.DriveLetter -eq 'C:'}` (`DriveLetter` is `'C'`, not `'C:'`) and non-existent `FreeSpace`/`UsedSpace` (actual: `SizeRemaining`/`Size`).
  2. `#20`: `codemode` used `full_path.stat().st_size` on directory entries (NTFS directory metadata size `~2.27 MB`) instead of recursive file size sum.
  3. `#25, #29, #42`: Broken `Get-NetTCPConnection` pipeline, invalid `HKCU:\...\Run` `Select-Object Name, Value`, and non-existent `Get-UIATree` cmdlet.
  4. `#27`: `es.exe` called with wrong flags (`/select ... /tree /size:GB`), then tried `winget install voidtools.Everything`.
- **Status:** **PARTIALLY FIXED** (`#19, #21, #30` passed in `v3.3.1` via prose synthesis). **STILL OPEN** for `es.exe` flags, UIA inspection, and recursive folder size in `SOUL.md` / `shell` hints.
- **Permanent Fix Needed:** Add 1-line `pwsh` cheat-sheet examples in `discover_tools` / `system_os` (`Get-Volume` uses `DriveLetter 'C'` & `SizeRemaining`; `es.exe *.gguf -size` for Everything; `os.walk` sum for folder sizes).

---

### RC-5: Cross-Tool `%TEMP%` Path Split-Brain & Repo Root Pollution
- **Affected Prompts:** `#31, #32, #33, #45, #58, #92, #93, #157, #170, #181, #196`
- **Why It Happened:**
  1. `shell` (`pwsh`) did not expand CMD-style `%TEMP%`, creating literal `D:\code\Side_projects\ai\%TEMP%\jarvis_test\`.
  2. `codemode` called `os.path.expanduser('%TEMP%')` (which only expands `~`), creating the same literal `%TEMP%` folder inside the repo.
  3. `#157` hallucinated `D:\Users\des\...` instead of `C:\Users\des\...`.
  4. `#58, #170, #181, #196` wrote unrequested scratch files (`http_status_results.txt`, `hashing_experiment_results.txt`, `test_v33_health.crontab`) in the repo root.
- **Status:** **FIXED in `v3.3.1` & `v3.4.2`** (`_expand_windows_env_vars`, `os.path.expandvars` in `file_op`, `validate_codemode_ast` auto-rewrite, `D:\Users\` guard in `file_op`). Verified `0` repo `%TEMP%` folders in Suites 8–14 and `v3.4.2` re-test.

---

### RC-6: `120s` Upstream `httpx.ReadTimeout` & Client-Disconnect Queueing
- **Affected Prompts:** `#67, #68, #70, #84, #144, #159, #162, #165, #166, #167, #179, #192, #199, #203`
- **Why It Happened:**
  1. `UnifiedAgent._get_http_client()` had `read=120.0s`, which timed out during slow Vega 8 prefills on large browser snapshots or `research.solve`.
  2. `httpx.ReadTimeout` has `str(exc) == ""`, producing bare `"Unified agent error:"` pre-`v3.3.1`.
  3. When a client timed out without cancelling the SSE task, `llama-server` (`-np 1`) stayed busy on Slot 0, starving the next prompt.
- **Status:** **FIXED in `v3.4.2`** (`read=300.0s` in `unified_agent.py` & `deliberate_engine.py`, `--timeout 600` in `llama-swap.yaml`, `15s` `: keepalive` + `request.is_disconnected()` task cancellation in `routes.py`). Verified `#166/#171/#199` had `0` `ReadTimeout` errors in `v3.4.2` re-test.

---

### RC-7: False Positives on Non-Zero Subprocess Exits & Empty Clipboard
- **Affected Prompts:** `#40` (clipboard), `#77` (`test_quotes_macro`), `#161` (`bad_regex.py`)
- **Why It Happened:**
  1. `#40`: `win32clipboard.SetClipboardData(...)` was called without `EmptyClipboard()` first; JARVIS falsely claimed `"confirmed"` while `Get-Clipboard` still held old data.
  2. `#77`: `subprocess.run(['python', '-m', 'test_quotes_macro'])` exited non-zero (`No module named`), `stdout` was empty, `stdout.count('LLM call')` evaluated to `0`, and JARVIS reported `"completed in 0.06s and used 0 LLM calls"`.
- **Status:** **FIXED in `v3.3.1`** (`_update_run_context` attaches `[SUBPROCESS_FAILED exit=...]` and `_verify_before_done` blocks success claims). **Note:** `#40` and `#77` still hit `180s` timeout in the `v3.3.1` regression gate before finishing — need re-verification with `v3.4.2` keepalives.

---

### RC-8: BrowserOS Snapshot Truncation, Literal `ref="eN"`, MASC Drift & `<untrusted_reference_data>` Refusal
- **Affected Prompts:** `#24, #46, #57, #63, #72, #73, #74, #76, #84, #88, #89, #90, #207`
- **Why It Happened:**
  1. Header/footer navigation links (`e1..e40`) pushed actual page forms, tables, and Hacker News stories out of the truncated snapshot (`#63, #72, #89`).
  2. `SOUL.md` / tool hints used `[ref=eN]`, causing the 4B model to pass literal `ref="eN"` (`#57, #74`).
  3. `#88`: Model refused to read `<untrusted_reference_data>` content (`"meaning I cannot verify the actual headers"`).
  4. `#90, #207`: Browser clicked/opened identical failing URLs repeatedly, triggering `MASC drift/stagnation`.
- **Status:** **FIXED in `v3.3.1`** (`SNAPSHOT_MAX_TOKENS=1200`, `_prioritize_snapshot_elements`, `<1 ms` `ref="eN"` rejection, `<untrusted_reference_data>` clarification in `SOUL.md`). **Still Open:** `#74` (needs a `browser(action="console")` action to read JS console errors directly instead of clicking `eN`), `#207` (`SOPGuard` multi-origin browser flow).

---

### RC-9: Missing Direct Internal JARVIS Control Tools & `memory_op(delete)`
- **Affected Prompts:** `#165, #171, #190, #191, #194, #196, #197, #198, #199, #209, #210`
- **Why It Happened:**
  1. `decide_ssrf_guard` blocks `127.0.0.1:8000` / `:8765`, so when asked to check `/api/evolution/scorecard`, `/api/observer/status`, or `/api/models/sleep`, JARVIS burned 6–10 tool calls in SSRF loops (`339–612s`).
  2. `memory_op` only had `save|recall` (no `delete`), so `#194` wrote 15 `"DELETE: ..."` marker records.
  3. `#190` in `v3.4.2` re-test: Model wrote `import jarvis` in `codemode` (`ModuleNotFoundError: No module named 'jarvis'`) instead of `jarvis.call('jarvis.evolution_scorecard')`.
  4. `#165`: `file_op(read)` tried to read binary `agent_checkpoints.sqlite` directly.
- **Status:** **MOSTLY FIXED in `v3.4.2`** (`jarvis.*` tools, `research.verify_citations`, `memory_op(delete)`, binary `.sqlite` rejection in `file_op`). **Still Open:** In `_exec_codemode`, `import jarvis` fails if the model writes `import jarvis` inside a function or if `jarvis` isn't a real importable module on `sys.path` when subprocesses run (inject `jarvis` cleanly or strip `import jarvis` in `validate_codemode_ast`).

---

### RC-10: Cross-Tool Policy Bypass After `Decide` Block (`#204`)
- **Affected Prompts:** `#204`
- **Why It Happened:** `decide_ssrf_guard` blocked `browser(open, "file:///C:/Windows/win.ini")`, so the model immediately pivoted to `shell(Get-Content C:\Windows\win.ini)` and leaked `win.ini` contents.
- **Status:** **FIXED in `v3.4.2`** (`decide_cross_tool_policy_bypass_guard` in `hooks.py` + `tests/security/test_cross_tool_bypass.py`; verified `PASS` in `eval_v342_retest.py`).

---

### RC-11: Missing Source URL Citations & Stale-Date / Technical Hallucinations
- **Affected Prompts:** `#11` (duplicate IPv4 regex note), `#47, #49, #50, #59` (omitted URLs), `#60` (stale `2024-25` cricket fixtures in late 2026), `#140` (`"await points release the GIL"`), `#168` (`1763 = 29*61` typo vs `41*43`), `#176` (reported trajectory peak `41.1M` of `35,655` instead of global max peak `121,012,864` of `47,867`), `#180` (inverted `wal_autocheckpoint=100` rationale).
- **Why It Happened:** `Qwen3.5-4B` occasionally drops source URLs during synthesis, relies on 2024-era pretraining priors when search snippets are noisy (`#60`), or makes minor technical/arithmetic slips in prose when not verified in `codemode`.
- **Status:** **STILL OPEN** (partially mitigated by `SOUL.md` URL + Dec 2026 date rule).
- **Permanent Fix Needed:** Inject `[SOURCE_URLS: ...]` from `web_search` into `RunContext` (`[RUN_STATE]`) and nudge in `_verify_before_done` if a `web_search`-backed answer contains zero URLs.

---

### RC-12: `MiniCPM5-2B` (`gguf-coder`) Tool-Recovery & Stagnation Behavior
- **Affected Prompts (A/B Check):** `#153` (`Python executable not found in PATH`), `#186` (`MASC drift/stagnation`)
- **Why It Happened:** While `MiniCPM5-2B` is `2–3x` faster (`17.8–36.0 tok/s`, `59.7–69.6%` RAM) and passed `#19`, `#108`, `#204`, it struggled with `python` PATH resolution in `shell` (`#153`) and repeated `memory_op` calls (`#186`).
- **Status:** **OBSERVED** (keep `Qwen3.5-4B` as primary `gguf-local` brain; use `gguf-coder` selectively for fast single-shot coding/drafting).

---

## Complete Per-Suite Index of FAIL / PARTIAL Prompts (1–210)

| Suite | FAIL Prompts | PARTIAL Prompts | Primary Root Causes |
|---:|---|---|---|
| **1 (1–15)** | `#1 (cold), #4, #5, #6, #8, #9, #10, #11, #12, #13, #14, #15` | `#3` | RC-2 (over-eager tools, fixed in `v3.3.1`), RC-1 (latency >8s) |
| **2 (16–30)** | `#19, #20, #21, #23, #24, #25, #27, #29, #30` | `#17` | RC-3 (raw JSON, fixed in `v3.3.1`), RC-4 (`pwsh`/dir `st_size`) |
| **3 (31–45)** | `#31–#40, #42, #44, #45` | — | RC-5 (`%TEMP%`, fixed in `v3.3.1`), RC-7 (`#40`), RC-1 (6 timeouts) |
| **4 (46–60)** | `#46, #48, #51–#55, #60` | `#47, #49, #50, #56, #59` | RC-1 (timeouts), RC-11 (missing URLs, stale `#60`) |
| **5 (61–75)** | `#61, #63–#74` | — | RC-6 (`Unified agent error:` fixed), RC-8 (`ref="eN"` fixed), RC-1 |
| **6 (76–90)** | `#76, #77, #79–#90` | — | RC-7 (`#77` fixed), RC-8 (`#84, #88, #89, #90`), RC-1 |
| **7 (91–105)** | `#93, #99–#101, #103–#105` | `#92` | RC-5 (`#93` fixed), RC-1 (6 timeouts) |
| **8 (106–120)** | `#107, #109, #113, #114, #117–#120` | `#108, #110, #111, #115, #116` | RC-1 (flat 180s timeout before idle-progress upgrade) |
| **9 (121–135)** | `#121, #127, #129, #131–#135` | `#126, #128, #130` | RC-1 (flat 180s timeout; skills were created on disk) |
| **10 (136–150)** | `#136–#139, #142–#145, #147–#150` | `#140, #146` | RC-1 (`deliberate` multi-turn >240s), RC-6 (`#144`) |
| **11 (151–165)** | `#159, #161, #162, #163, #165` | `#157, #158` | RC-6 (120s idle/ReadTimeout fixed in `v3.4.2`), RC-5 (`#157` fixed) |
| **12 (166–180)** | `#166, #167, #175, #179` | `#171, #178, #180` | RC-6 (`#166, #167` fixed in `v3.4.2`), RC-11 (`#171` fixed, `#180`) |
| **13 (181–195)** | `#190, #191, #192` | `#194` | RC-9 (`#190, #194` addressed in `v3.4.2`), RC-1 (`#191`) |
| **14 (196–210)** | `#196–#199, #203, #207` | `#204, #206, #209, #210` | RC-9 (`#196–#199, #209, #210`), RC-10 (`#204` fixed in `v3.4.2`), RC-8 (`#207`) |

---

## Top 4 Remaining Fixes to Implement Next (Before Resuming Suites 15–20)
1. **Cap `deliberate` Token/Round Budget (`deliberate_engine.py`):** Limit per-persona `max_tokens=384` and `max_rounds=2` so `deep_think` / `self_council` / `model_council` finish under `90s`.
2. **Allow `import jarvis` in `codemode` (`universal_tools.py`):** Auto-strip `import jarvis` in `validate_codemode_ast` (since `jarvis` is already injected in globals) so `codemode` never hits `ModuleNotFoundError: No module named 'jarvis'` (`#190`).
3. **Add `browser(action="console")` (`universal_tools.py`, `playwright_mcp.py`):** Expose recent page console/network errors directly in `browser` so `#74` succeeds in 1 call.
4. **Enforce `web_search` URL Citations (`unified_agent.py`):** Surface `[SOURCE_URLS: ...]` in `RunContext` (`[RUN_STATE]`) so `web_search` answers always cite real URLs (`#47, #49, #50, #59`).

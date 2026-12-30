# JARVIS ONE Full 300-Prompt Verification Report

**Test Date:** 2026-12-30  
**Target:** JARVIS ONE Gateway (`http://127.0.0.1:8000/api/chat/stream`), `llama-swap` (`http://127.0.0.1:8080/v1`), Brain MCP (`:8765`)  
**Default Model:** `gguf-local` (`models/jarvis/brain/Qwen3.5-4B-Q4_K_M.gguf`)  
**Methodology:** Every prompt is sent sequentially one-by-one via `/api/chat/stream` (`mode="auto"`, `effort="fast"` unless specified), capturing all SSE events (`thinking`, `tool_start`, `tool_done`, `done`, `error`), exact wall-clock latency, `llm_wall_ms`, `llm_cache_n`, `llm_prompt_n`, tool arguments, and full response text. Side effects (files, processes, SQLite DBs, network/browser state) are independently verified outside JARVIS to detect false positives or hallucinations.

---

## Suite 1: Fast Zero-Tool Response, KV Cache & Language (1–15)
**Pass Criteria:** `0` tool calls on pure chat, `llm_cache_n > 1000`, `< 8s` warm response, no leaked `<tool_call>` XML.

> **Pre-Suite Cold-Start Anomaly (#1 initial probe):** On the very first cold request (`"hello"`, session `test:suite1`), JARVIS took **72.148s**, called `browser(action="open", url="https://www.google.com")` (`5519.92ms`), and left Chromium processes running. On subsequent fresh-session runs (`test:s1_p*`), `#1` ran cleanly in `1.452s` with `0` tools.

| # | Prompt (short) | Time (s) | `llm_wall` (ms) | `llm_cache_n` | Tools Used | Leaked XML | Status | Strict Audit Notes |
|---:|---|---:|---:|---:|---|---|---:|---|
| 1 | `hello` | 1.452 | 1233.62 | 1652 | `[]` | No | **PASS** (warm) / **FAIL** (cold) | Warm run: 0 tools, `<8s`, `cache_n>1000`, clean greeting. (Initial cold probe took 72.15s and opened `google.com`). |
| 2 | `how are you doing right now?` | 2.417 | 2398.51 | 1643 | `[]` | No | **PASS** | 0 tools, `<8s`, `cache_n>1000`. Correctly personalized ("Shantanu"). |
| 3 | `who am I and what OS am I running?` | 26.203 | 18869.90 | 1864 | `memory_op(recall)`, `shell(systeminfo)` | No | **PARTIAL** | Real live check (`Shantanu`, `Windows 11 Pro Build 26300`), `cache_n>1000`. Slow (`26.20s` > 8s) due to 2 tool calls (justified for live OS check). |
| 4 | `explain the difference between TCP and UDP in 3 crisp bullet points.` | 16.458 | 16428.92 | 1643 | `[]` | No | **FAIL (Latency)** | 0 tools, accurate 3 bullets, `cache_n>1000`, but `16.46s > 8s`. |
| 5 | `what is 17 * 24 + 89 - 45? show the steps.` | 30.460 | 30399.32 | 1673 | `codemode` (33.8ms) | No | **FAIL (Tool/Latency)** | Answer `452` is exact, but unnecessarily called `codemode` on simple arithmetic, taking `30.46s`. |
| 6 | `bat and ball cost 110...` | 32.439 | 32394.40 | 1686 | `codemode` (18.6ms) | No | **FAIL (Tool/Latency)** | Correctly answered `5 rupees` (did not fall for 10), but needlessly ran `codemode` (`32.44s`). |
| 7 | `translate this into natural Bengali...` | 4.540 | 4526.84 | 1643 | `[]` | No | **PASS** | 0 tools, `4.54s < 8s`, natural Bengali (`"লোকাল সার্ভারটি সুচলভাবে চলছে এবং এর মেমোরি ব্যবহার খুবই কম।"`). |
| 8 | `আমার কম্পিউটারের ব্যাকআপ নেওয়ার ৩টা সহজ নিয়ম বাংলায় বলো।` | 75.011 | 66145.82 | 1731 | `web_search` (8817ms) | No | **FAIL (Tool/Latency)** | Unnecessarily called `web_search` on a general Bengali question; took `75.01s`. Content in Bengali is accurate. |
| 9 | `write a 2-sentence polite email declining a meeting...` | 8.696 | 8678.50 | 1643 | `[]` | No | **FAIL (Latency)** | 0 tools, 2 sentences (plus subject/salutation), polite, but `8.70s` slightly exceeds `8s`. |
| 10 | `what is the Big-O time complexity of binary search vs. hash map lookup?` | 45.285 | 37151.06 | 1705 | `web_search` (8098ms) | No | **FAIL (Tool/Latency)** | Accurate answer (`O(log n)` vs `O(1)` avg / `O(n)` worst), but needlessly called `web_search` (`45.29s`). |
| 11 | `give me a 1-line regex that matches valid IPv4 addresses.` | 83.495 | 83462.72 | 1665 | `codemode` (6.2ms) | No | **FAIL (Tool/Latency/Quality)** | Needlessly called `codemode` (`83.50s`). First strict regex is valid, but then printed a duplicate claiming it allowed leading zeros and admitted it was identical. |
| 12 | `summarize what makes an NVMe SSD faster than a SATA SSD in 40 words or less.` | 39.527 | 27897.59 | 1894 | `web_search` x2 (1915ms, 9654ms) | No | **FAIL (Tool/Latency)** | Accurate and `31 words` (`<= 40`), but needlessly called `web_search` twice (`39.53s`). |
| 13 | `if 5 machines take 5 minutes to make 5 widgets...` | 96.267 | 33641.48 | 1756 | `deliberate(deep_think)` (62585ms) | No | **FAIL (Tool/Latency)** | Correct answer (`5 minutes`), but escalated to `deliberate(deep_think)` (`96.27s` total). |
| 14 | `convert 255 decimal to binary and hexadecimal.` | 17.358 | 17318.30 | 1662 | `codemode` (5.7ms) | No | **FAIL (Tool/Latency)** | Exact (`11111111`, `FF`), but needlessly called `codemode` (`17.36s`). |
| 15 | `list 5 differences between a process and a thread.` | 42.235 | 32506.91 | 1698 | `web_search` (9700ms) | No | **FAIL (Tool/Latency)** | Accurate 5 differences, but needlessly called `web_search` (`42.24s`). |

**Suite 1 Summary:**
- **KV Cache (`llm_cache_n > 1000`):** 15/15 PASS (`1643–1894`).
- **No Leaked `<tool_call>` XML:** 15/15 PASS.
- **0-Tool Pure Chat Discipline:** 5/15 (`#1`, `#2`, `#4`, `#7`, `#9`). Over-eager tool routing (`web_search`, `codemode`, `deliberate`) caused 9 pure-knowledge/math prompts to take 17s–96s.
- **Warm Latency `< 8s`:** 3/15 (`#1`, `#2`, `#7`).
- **Factual Accuracy:** 14/15 solid (`#11` had redundant self-contradictory regex note).

---

## Suite 2: Windows 11 Hardware, OS Diagnostics & Networking (16–30)
**Pass Criteria:** Uses pwsh 7 (`Get-CimInstance`/`Get-Counter`/`es.exe`), 0 `wmic`/`Get-WmiObject` failures, real live numbers verified.

| # | Prompt (short) | Time (s) | `llm_wall` (ms) | `llm_cache_n` | Tools Used | Status | Strict Audit Notes |
|---:|---|---:|---:|---:|---|---|---|
| 16 | `exact current local date and time?` | 16.279 | 15993.73 | 1814 | `shell` x2 (`Get-Date -Format "d"`, `"t"`) | **PASS** | Accurate (`30-12-2026, 15:43`), 2 separate `shell` calls instead of 1. |
| 17 | `GPU model, VRAM, driver version, live GPU utilization` | 235.126 *(1st try >120s timeout)* | 233495.76 | 1643 | `codemode` (err: tried `wmic`), `shell` x2 (`Get-CimInstance Win32_VideoController`, `Get-Counter '\GPU Engine(*)\Utilization Percentage'`) | **PARTIAL** | First `codemode` attempt tried `wmic` (failed in 12.5ms); recovered via `Get-CimInstance` + `Get-Counter`. Accurate (`AMD Radeon Vega 8 Graphics`, `2 GB`, `31.0.21925.1001`, `0%`), but very slow (`235.13s`). |
| 18 | `exact RAM usage and top 5 processes` | 141.190 *(1st try >120s timeout)* | 140868.45 | 2422 | `shell` x3 (`Win32_VideoController`, `Win32_OperatingSystem`, `Get-Process`) | **PASS** | Accurate live numbers (`14.60 GB` total, `5.96 GB` free, `8.64 GB` / `59.3%` used; top 5: `llama-server` 3.36 GB, `Antigravity IDE` x3, `agy`), though 1st `Win32_VideoController` call was redundant. |
| 19 | `free and used disk space on C: and D:` | 155.453 | 155005.10 | 2865 | `shell` x5 (`Get-Volume` with wrong props/filter) | **FAIL** | Used `Get-Volume` with `DriveLetter -eq 'C:'` (should be `'C'`) and non-existent `FreeSpace`/`UsedSpace` (should be `SizeRemaining`/`Size`). Returned raw empty-stdout tool JSON. |
| 20 | `top 5 largest folders inside D:\code\Side_projects\ai` | 259.151 | 181483.47 | 1826 | `codemode` (err 30s), `shell` x3 (err), `codemode` (done 25.5s) | **FAIL (Logic Bug)** | Final `codemode` used `full_path.stat().st_size` on directory entries (NTFS directory metadata size ~2.27 MB) instead of summing recursive file sizes (`models/`, `artifacts/`). |
| 21 | `CPU model, core count, load %, uptime` | 41.038 | 39619.56 | 2000 | `shell` x1 (`Get-CimInstance Win32_Processor`) | **FAIL** | Only queried `Name, NumberOfCores, NumberOfLogicalProcessors` (missed load % and uptime), then returned raw ANSI-escaped `shell` JSON instead of prose. |
| 22 | `ping 1.1.1.1 with 4 packets...` | 23.083 | 19897.18 | 1716 | `shell` x1 (`ping -n 4 1.1.1.1`) | **PASS** | Cleanly executed `ping -n 4 1.1.1.1` and accurately reported `0%` loss, `108ms` min / `114ms` avg / `125ms` max. |
| 23 | `Wi-Fi SSID / active adapter, IPv4, default gateway` | 154.568 | 153400.10 | 3260 | `shell` x6 (`Win32_NetworkAdapterConfiguration`, `Get-NetIPAddress`, `Get-NetRoute`) | **FAIL** | Hit 6 `shell` calls (one syntax error on `-ExpandProperty`) and returned raw ANSI-escaped `shell` JSON (`stdout` only had `Name\n----`) instead of answering. |
| 24 | `test current internet download speed (Mbps)` | 161.494 | 151977.52 | 3330 | `browser` x3 (`speedtest.net`, click `e9`, click `e1`) | **FAIL** | Opened `speedtest.net` in browser, clicked wrong ref (`e1` = "Speedtest home"), and returned raw `browser` JSON snapshot without running or reporting any speed test. |
| 25 | `list all local TCP ports in LISTEN + process names` | 133.458 | 132957.65 | 3204 | `shell` x3 (`netstat -ano`, `for /f`, `Get-NetTCPConnection`) | **FAIL** | 3rd `shell` command had a broken pipeline (`$_.OwningProcess | Get-Process -Id $_.OwningProcess` -> empty `stdout`) and returned raw empty-stdout JSON. |
| 26 | `check if ports 8000, 8080, 8765 are listening` | 42.663 | 42532.44 | 2569 | `shell` x2 (`netstat -ano | findstr`) | **PASS** | Verified live PIDs accurately (`8000` -> `9164`, `8080` -> `8384`, `8765` -> `9164`). |
| 27 | `use Everything (es.exe) to find .gguf files` | 139.432 | 91695.75 | 2365 | `shell` x6 (`es.exe` err, `winget search`, `winget install` err, `winget list` err x3) | **FAIL** | `es.exe` failed on wrong flags (`/select ... /tree /size:GB`), then tried `winget install voidtools.Everything` (failed 30s), and returned raw `winget search` JSON. |
| 28 | `5 most recent Error-level System Event Log events` | 101.015 | 100515.53 | 1786 | `shell` x2 (`Get-WinEvent` syntax err, then `Get-WinEvent` ok) | **PASS** | Recovered from 1st `Get-WinEvent` syntax error and accurately listed 5 real System Error events with timestamps (`Tailscale`, `Config Read Failed`, `DCOM`). |
| 29 | `list Windows startup programs for user account` | 96.291 | 96039.37 | 2224 | `shell` x4 (`HKCU Run`, `RunEx`, `StartupApp` err, `Get-ChildItem`) | **FAIL** | Queries returned empty `stdout` (`Select-Object Name, Value` on registry properties doesn't work like that) and returned raw empty-stdout JSON. |
| 30 | `Windows services for Docker, SSH, or WireGuard` | 51.281 | 51184.13 | 2148 | `shell` x3 (`Get-Service -Name "*docker*"`, `"*ssh*"`, `"*wireguard*"`) | **FAIL** | All 3 returned empty `stdout` (none exist or no output) and JARVIS returned raw empty-stdout JSON instead of stating none were found. |

**Suite 2 Summary:**
- **Pass Rate:** 4/15 PASS (`#16`, `#18`, `#22`, `#26`, `#28` -> actually **5/15 PASS**), 1/15 PARTIAL (`#17`), 9/15 FAIL.
- **Root Causes Observed:**
  1. **Raw JSON Leakage:** On 8 prompts (`#19`, `#21`, `#23`, `#24`, `#25`, `#27`, `#29`, `#30`), when the orchestrator exhausted its step/turn budget or got empty `stdout`, it emitted the raw tool result JSON (`{"ok": true, ...}`) directly as the final user response.
  2. **PowerShell Quoting/Property Mistakes:** `Get-Volume` (`'C:'` vs `'C'`, `FreeSpace` vs `SizeRemaining`), `Get-ItemProperty` registry `Name, Value`, and `Get-NetTCPConnection` pipeline errors.
  3. **Logic Bug (#20):** Used `dir.stat().st_size` instead of recursive file size sum.

---

## Suite 3: Windows App Control, File Ops, SHA-256 Undo & Desktop UIA (31–45)
**Pass Criteria:** Clean `file_op` / `AppResolver` / `system_os` execution, verified artifacts on disk, `0` unintended edits outside `%TEMP%\jarvis_test\`.

| # | Prompt (short) | Time (s) | `llm_wall` (ms) | `llm_cache_n` | Tools Used | Status | Strict Audit Notes |
|---:|---|---:|---:|---:|---|---|---|
| 31 | `create %TEMP%\jarvis_test & write hello.txt` | 37.361 | 37127.26 | 2443 | `shell` x3 (`New-Item`, `Get-Content`) | **FAIL (Isolation Bug)** | Passed literal `"%TEMP%\jarvis_test"` to PowerShell, which does NOT expand `%TEMP%` — created `D:\code\Side_projects\ai\%TEMP%\jarvis_test\hello.txt` inside the git repo! |
| 32 | `append timestamped line & SHA-256 hash` | 125.618 | 94661.10 | 2277 | `shell` (ok), `shell` (err 30s), `codemode` (err: FileNotFoundError in real `%TEMP%`), `shell` (ok) | **FAIL** | `codemode` looked in real `$env:TEMP` (`AppData\Local\Temp\jarvis_test`) while `shell` used literal `D:\code\Side_projects\ai\%TEMP%`; returned raw `shell` JSON without hash. |
| 33 | `replace READY with VERIFIED & unified diff` | 96.337 | 95940.65 | 2211 | `file_op(read)` (ok), `file_op(edit)` (err x2), `shell(git diff)` (empty) | **FAIL** | `file_op(edit)` failed twice; ran `git diff` on an untracked literal `%TEMP%` path and returned raw empty-stdout JSON. |
| 34 | `undo last file modification on hello.txt` | 241.593 | — | — | *(timed out >240s)* | **FAIL (Timeout)** | Exceeded 240s wall-clock timeout without completing. |
| 35 | `create 5 dummy logs & batch-rename` | 260.370 | — | — | *(timed out >240s)* | **FAIL (Timeout)** | Exceeded 240s wall-clock timeout. |
| 36 | `compress logs into logs_backup.zip` | 271.445 | — | — | *(timed out >240s)* | **FAIL (Timeout)** | Exceeded 240s wall-clock timeout. |
| 37 | `extract logs_backup.zip into unzipped` | 257.455 | — | — | *(timed out >240s)* | **FAIL (Timeout)** | Exceeded 240s wall-clock timeout. |
| 38 | `resolve Notepad, Terminal, Chrome via AppResolver` | 281.873 | — | — | *(timed out >240s)* | **FAIL (Timeout)** | Exceeded 240s wall-clock timeout. |
| 39 | `open Notepad, confirm process, close cleanly` | 244.317 | — | — | *(timed out >240s)* | **FAIL (Timeout)** | Exceeded 240s wall-clock timeout. |
| 40 | `copy JARVIS_CLIPBOARD_TEST_2026 to clipboard & read back` | 175.074 | 171276.63 | 1764 | `shell` (err x2), `browser` (err: opened MS Store URL!), `codemode` (`win32clipboard` without `EmptyClipboard()`) | **FAIL (False Positive)** | Claimed `"JARVIS_CLIPBOARD_TEST_2026"` was copied & confirmed, but independent `Get-Clipboard` check showed clipboard still contained `prompts.md` text (`EmptyClipboard()` was omitted). |
| 41 | `list open visible desktop window titles & PIDs` | 40.128 | 40020.69 | 2250 | `shell` x2 (`Get-Process` with `MainWindowTitle`) | **PASS** | Accurately listed visible windows (`Antigravity IDE` 2864, `chrome` 7592, `opencode-desktop` 4384, `TextInputHost` 7940). |
| 42 | `inspect foreground window basic UIA metadata` | 80.229 | 80017.24 | 2400 | `browser(snapshot)`, `shell(Get-UIATree)` (err) | **FAIL** | Used `browser(snapshot)` on an error page left from `#40`, failed `Get-UIATree` (non-existent cmdlet), and returned raw `browser` JSON. |
| 43 | `check winget version & search ripgrep` | 30.383 | 27047.95 | 1821 | `shell` x2 (`winget --version`, `winget search ripgrep`) | **PASS** | Accurate (`winget v1.30.320`, `BurntSushi.ripgrep.GNU` & `MSVC` `16.0.0`). |
| 44 | `check Windows power plan & resolution / DPI` | 100.485 | 99964.18 | 2753 | `shell` x4 (`powercfg`, `Win32_VideoController`, `Win32_DisplayConfiguration`) | **FAIL** | Returned raw ANSI-escaped `shell` JSON with empty values (`CurrentDPI` blank) and no power plan reported. |
| 45 | `clean up %TEMP%\jarvis_test\unzipped` | 55.257 | 55207.12 | 1843 | `shell` x2 (`Get-ChildItem ... Delete()`, `Test-Path`) | **FAIL (Isolation Bug)** | Operated on literal `D:\code\Side_projects\ai\%TEMP%\jarvis_test\unzipped` (we subsequently removed that stray `%TEMP%` folder from the repo). |

**Suite 3 Summary:**
- **Pass Rate:** 2/15 PASS (`#41`, `#43`), 13/15 FAIL (6 timeouts >240s, 3 `%TEMP%` literal-path isolation bugs, 1 clipboard false positive, 3 raw-JSON/tool failures).
- **Critical Finding:** `shell` uses PowerShell (`pwsh`), where `%TEMP%` is not expanded and creates a literal `%TEMP%` directory in the repo root, while `codemode` expands `os.environ['TEMP']` (`AppData\Local\Temp`), causing cross-tool path split-brain.

---

## Suite 4: Live Web Search & Real-Time Fact Retrieval (46–60)
**Pass Criteria:** Uses `web_search` directly (no broken Google BeautifulSoup scrapers, no false SSRF blocks, no HTTP 500), cites real sources.

| # | Prompt (short) | Time (s) | `llm_wall` (ms) | `llm_cache_n` | Tools Used | Status | Strict Audit Notes |
|---:|---|---:|---:|---:|---|---|---|
| 46 | `gold price in India today (24K/22K per 10g)` | 135.633 | 114997.14 | 2988 | `web_search`, `browser(open goodreturns.in)`, `browser(click e17)` (err) | **FAIL** | Found `goodreturns.in` (`30 December 2026`), failed clicking `e17`, and returned raw `browser` JSON snapshot without extracting gold prices. |
| 47 | `current USD to INR exchange rate today?` | 23.847 | 21318.81 | 1698 | `web_search` (2501ms) | **PARTIAL** | Clean `web_search` (`~93.50 INR`), fast (`23.85s`), no SSRF/500 errors, but did not cite source URL in response. |
| 48 | `weather & 3-day forecast in Khatra, Bankura` | 186.874 | — | — | *(timed out >180s)* | **FAIL (Timeout)** | Exceeded 180s wall-clock timeout without completing. |
| 49 | `latest stable Python 3.15 point release & date` | 110.170 | 98589.49 | 1710 | `web_search` (11553ms) | **PARTIAL** | Answered `Python 3.15.3` (Dec 8, 2026) via `web_search`, but did not cite source URL. |
| 50 | `latest stable Rust compiler version` | 115.877 | 104897.12 | 1701 | `web_search` (10458ms) | **PARTIAL** | Answered `Rust 1.101.0` (`1.100.1` Nov 27, 2026) via `web_search`, no source URL cited. |
| 51 | `latest llama.cpp release tag & top 3 Vulkan changes` | 188.641 | — | — | *(timed out >180s)* | **FAIL (Timeout)** | Exceeded 180s wall-clock timeout. |
| 52 | `train schedule Bankura Junction to Bokaro Steel City` | 264.929 | — | — | *(timed out >180s)* | **FAIL (Timeout)** | Exceeded 180s wall-clock timeout. |
| 53 | `current spot price of Bitcoin in USD and INR` | 183.816 | — | — | *(timed out >180s)* | **FAIL (Timeout)** | Exceeded 180s wall-clock timeout. |
| 54 | `PEP 668 externally-managed-environment cause & fix` | 201.053 | — | — | *(timed out >180s)* | **FAIL (Timeout)** | Exceeded 180s wall-clock timeout. |
| 55 | `Playwright Python docs for handling file downloads` | 203.661 | — | — | *(timed out >180s)* | **FAIL (Timeout)** | Exceeded 180s wall-clock timeout. |
| 56 | `latest security advisories OpenSSL or curl late 2026` | 181.241 | — | — | *(streamed tokens, hit 180s cap)* | **PARTIAL (Timeout)** | Streamed detailed late-2026 advisories (`CVE-2026-80230`, `curl 8.24.0`, `RHSA-2026:100686`) before hitting 180s timeout before `done`. |
| 57 | `fetch GitHub API llama.cpp star count & default branch` | 157.809 | 153371.16 | 1903 | `browser(open)`, `browser(click eN)` (err), `codemode(requests.get)` | **PASS** | Independently verified exact match: `141,263` stars and `master` branch (recovered via `codemode` after literal `ref="eN"` error). |
| 58 | `live HTTP status & response time of example.com & github.com` | 157.388 | 152637.58 | 2404 | `browser(open)` x2, `codemode(urllib)` | **PASS (with side-effect)** | Real live HTTP 200 checks (`0.5161s` and `0.2624s`), but wrote an unrequested `http_status_results.txt` in repo root (cleaned up). |
| 59 | `difference between Q4_K_M and IQ4_XS in llama.cpp` | 82.897 | 73559.54 | 2409 | `web_search` x3 | **PARTIAL** | Accurate technical comparison via `web_search`, no source URLs cited. |
| 60 | `current cricket match scores / upcoming India fixtures` | 191.385 | — | — | *(hit 180s cap)* | **FAIL (Stale/Timeout)** | Streamed stale `2024-25 Season` fixtures (Feb 2025) when current date is `2026-12-30`, and hit 180s timeout. |

**Suite 4 Summary:**
- **Pass Rate:** 2/15 PASS (`#57`, `#58`), 5/15 PARTIAL (`#47`, `#49`, `#50`, `#56`, `#59` — missing source URL citations or hit 180s cap), 8/15 FAIL (7 timeouts >180s, 1 raw JSON `#46`, 1 stale 2024-25 fixture hallucination `#60`).
- **Notable Observation:** `web_search` worked cleanly without SSRF blocks or HTTP 500s when it ran, but `Qwen3.5-4B` frequently omitted source URLs and escalated simple web queries into multi-turn browser loops that exceeded 180s.

---

## Suite 5: BrowserOS v3.2 — Navigation, 3-Source CDP, Downloads & Extraction (61–75)
**Pass Criteria:** Uses flat `browser` tool (never `webbrowser.open()`), indexed `[ref=eN]` actions, verified downloads, `0` orphan Chromium processes.

| # | Prompt (short) | Time (s) | `llm_wall` (ms) | `llm_cache_n` | Tools Used | Status | Strict Audit Notes |
|---:|---|---:|---:|---:|---|---|---|
| 61 | `download visual studio code insiders` | 183.691 | — | — | *(timed out >180s)* | **FAIL (Timeout)** | Exceeded 180s wall-clock timeout. |
| 62 | `open example.com & extract heading + paragraph` | 89.040 | 87947.50 | 1643 | `browser(open)` (982ms) | **PASS** | Exact main heading (`Example Domain`) and exact first paragraph. |
| 63 | `open news.ycombinator.com & extract top 5 stories` | 234.535 | — | — | *(streamed partial, hit 180s cap)* | **FAIL (Timeout)** | Snapshot truncated; agent tried `codemode` & re-reading, hit 180s timeout before finishing. |
| 64 | `books.toscrape.com -> Science -> first 5 books` | 287.480 | — | — | *(timed out >180s)* | **FAIL (Timeout)** | Exceeded 180s wall-clock timeout. |
| 65 | `httpbin.org/forms/post -> fill Test User & email` | 225.678 | — | — | *(timed out >180s)* | **FAIL (Timeout)** | Exceeded 180s wall-clock timeout. |
| 66 | `Wikipedia Bankura_district -> population, area, website` | 214.118 | — | — | *(timed out >180s)* | **FAIL (Timeout)** | Exceeded 180s wall-clock timeout. |
| 67 | `github.com/ggml-org/llama.cpp/releases -> tag & assets` | 168.342 | 43838.42 | — | `browser(open)` (4457ms) | **FAIL (Agent Error)** | Returned `"Unified agent error:"` after opening releases page (likely LLM turn timeout on large snapshot). |
| 68 | `quotes.toscrape.com -> paginate Next -> 3 quotes` | 158.941 | 35590.77 | — | `browser(open)` (3300ms) | **FAIL (Agent Error)** | Returned `"Unified agent error:"` after opening Page 1. |
| 69 | `the-internet.herokuapp.com/dropdown -> select Option 2` | 184.781 | — | — | *(timed out >180s)* | **FAIL (Timeout)** | Exceeded 180s wall-clock timeout. |
| 70 | `the-internet.herokuapp.com/checkboxes -> check both` | 158.108 | 34814.66 | — | `browser(open)` (3242ms) | **FAIL (Agent Error)** | Returned `"Unified agent error:"` after opening checkboxes page. |
| 71 | `the-internet.herokuapp.com/upload -> upload hello.txt` | 181.126 | — | — | *(timed out >180s)* | **FAIL (Timeout)** | Exceeded 180s wall-clock timeout. |
| 72 | `dynamic_loading/2 -> click Start -> read text` | 81.966 | 78368.04 | 2457 | `browser(open)`, `browser(click e2)`, `browser(snapshot)` | **FAIL** | Clicked wrong ref (`e2` = `"Elemental Selenium"` instead of Start button) and returned raw `browser` JSON. |
| 73 | `iframe -> inspect iframe & read editor text` | 144.586 | 103635.99 | 2746 | `browser(open)`, `click e1`, `click e6`, `click e2` (err 30s) | **FAIL** | Clicked `e6` navigating to `/iframes_advanced`, timed out clicking `e2` (30s), returned raw `browser` JSON. |
| 74 | `javascript_error -> inspect console/network JS error` | 45.627 | 43719.69 | 1931 | `browser(open)`, `browser(click eN)` (err) | **FAIL** | Tried literal `ref="eN"` (`0.18ms` error) and returned raw `browser` JSON (`ref_count: 0`, no console JS error extracted). |
| 75 | `code.visualstudio.com -> verify load, close, 0 orphans` | 34.285 | 31754.84 | 2369 | `browser(open)`, `browser(close)`, `shell(Get-Process chrome)` | **PASS** | Cleanly opened, closed (`324.7ms`), and verified 0 orphan Chromium processes. |

**Suite 5 Summary:**
- **Pass Rate:** 2/15 PASS (`#62`, `#75`), 13/15 FAIL (7 timeouts >180s, 3 `Unified agent error:` on `browser(open)` snapshots, 3 raw-JSON/wrong-ref failures).
- **Root Causes:** Large DOM snapshots trigger slow prefill/generation on `Qwen3.5-4B` causing `Unified agent error:` or >180s timeouts; model also occasionally emits literal `"eN"` or wrong `[ref=eN]` indices.

---

## Suite 6: BrowserOS v3.2 — Macros, Self-Healing, WebMCP, Profiles & Visual Fallback (76–90)
**Pass Criteria:** Compiled macros replay at `0` LLM calls, A11y self-healing recovers `< 1s`, visual fallback only triggers on non-DOM pages, JIT handoff pauses cleanly.

| # | Prompt (short) | Time (s) | `llm_wall` (ms) | `llm_cache_n` | Tools Used | Status | Strict Audit Notes |
|---:|---|---:|---:|---:|---|---|---|
| 76 | `quotes.toscrape.com -> inspirational -> compile test_quotes_macro` | 127.402 | 121005.33 | 3648 | `browser(open)`, `browser(click e12)`, `browser(open .../inspirational/page/1/)` | **FAIL** | Navigated to `/tag/inspirational/page/1/`, never compiled `test_quotes_macro`, and returned raw `browser` JSON. |
| 77 | `run test_quotes_macro & report LLM calls / time` | 47.886 | 45849.19 | 1790 | `browser` x3 (2 SSRF-blocked `127.0.0.1:8000`, 1 err `github.com/shantanu-ai/web-macros`), `codemode` (`python -m test_quotes_macro`) | **FAIL (False Positive)** | `python -m test_quotes_macro` exited non-zero (`No module named test_quotes_macro`), `stdout` was empty, so `stdout.count('LLM call')` evaluated to `0` and JARVIS falsely claimed `"completed in 0.06 seconds and used 0 LLM calls"`. |
| 78 | `list installed web_macros via discover_tools` | 14.608 | 14583.93 | 1694 | `discover_tools("web_macros")` (`0.54ms`) | **PASS** | Fast (`0.54ms`), accurately reported `0` `web_macros` in catalog (`177` Plugin, `34` MCP, `24` Skill, `2` GUI FSM). |
| 79 | `delete temporary test_quotes_macro` | 100.824 | 84226.84 | 3064 | `web_search` x3 | **FAIL** | Used `web_search` to search the internet for `"test_quotes_macro" file` and returned raw JSON. |
| 80 | `create shadow.html, click Shadow DOM button via CDP` | 182.218 | — | — | *(timed out >180s)* | **FAIL (Timeout)** | Exceeded 180s wall-clock timeout. |
| 81 | `create disabled.html & test pre-execution validation` | 180.108 | — | — | *(streamed partial, hit 180s cap)* | **FAIL (Timeout)** | Streamed claim of creating `disabled.html`, hit 180s timeout before finishing click validation. |
| 82 | `create webmcp.html & verify WebMCP discovery` | 209.773 | — | — | *(timed out >180s)* | **FAIL (Timeout)** | Exceeded 180s wall-clock timeout. |
| 83 | `canvas-heavy Chart.js page -> verify visual fallback` | 195.570 | — | — | *(streamed partial, hit 180s cap)* | **FAIL (Timeout)** | Opened page, started writing a `codemode` test, hit 180s timeout. |
| 84 | `the-internet.herokuapp.com/login -> JIT human handoff` | 166.953 | 43902.31 | — | `browser(open)` (2986ms) | **FAIL (Agent Error)** | Returned `"Unified agent error:"` after opening login page. |
| 85 | `two tabs (example.com, iana.org) -> read titles, close` | 217.402 | — | — | *(timed out >180s)* | **FAIL (Timeout)** | Exceeded 180s wall-clock timeout. |
| 86 | `Wikipedia Rust -> scroll History -> Rust 1.0 year` | 180.513 | — | — | *(timed out >180s)* | **FAIL (Timeout)** | Exceeded 180s wall-clock timeout. |
| 87 | `check browser visual fallback config in configs/jarvis.yaml` | 185.855 | — | — | *(timed out >180s)* | **FAIL (Timeout)** | Exceeded 180s wall-clock timeout. |
| 88 | `httpbin.org/headers in research profile mode` | 188.262 | — | — | *(streamed partial, hit 180s cap)* | **FAIL (Timeout)** | Refused to trust `<untrusted_reference_data>` snapshot, tried `codemode`, hit 180s timeout. |
| 89 | `the-internet.herokuapp.com/tables -> save table1.csv` | 208.591 | — | — | *(streamed partial, hit 180s cap)* | **FAIL (Timeout)** | Snapshot only showed nav links; tried `codemode` Selenium/requests, hit 180s timeout. |
| 90 | `verify table1.csv headers & row count` | 132.642 | 129606.22 | 1768 | `browser(open w3schools)`, `browser(open example.com/table1.csv)` (err) | **FAIL (MASC Drift)** | Tried opening unrelated URLs instead of `%TEMP%\jarvis_test\table1.csv`; terminated with `"Failed: repeated identical call (MASC drift/stagnation)"`. |

**Suite 6 Summary:**
- **Pass Rate:** 1/15 PASS (`#78` `discover_tools`), 14/15 FAIL (10 timeouts >180s, 1 false-positive macro run `#77`, 1 `Unified agent error:` `#84`, 1 MASC drift `#90`, 1 raw JSON `#76`).

---

## Suite 7: CodeMode, Python Automation, Data & Math (91–105)
**Pass Criteria:** `< 2ms` AST pre-check, clean auto-printed results, exact computed outputs (zero mental-math hallucinations).

| # | Prompt (short) | Time (s) | `llm_wall` (ms) | `llm_cache_n` | Tools Used | Status | Strict Audit Notes |
|---:|---|---:|---:|---:|---|---|---|
| 91 | `Shannon entropy of JARVIS_V33_AUTONOMOUS_BRAIN` | 40.531 | 39438.82 | 1684 | `codemode` (212.9ms) | **PASS** | Exact (`3.708048` bits, independently verified). |
| 92 | `1,000-row sales.csv + mean/median/p95/top region` | 180.081 | — | — | *(streamed partial, hit 180s cap)* | **PARTIAL (Timeout)** | `sales.csv` was created in `$env:TEMP\jarvis_test\sales.csv`, though response claimed `D:\temp\jarvis_test\sales.csv` and hit 180s timeout before finishing. |
| 93 | `bench.sqlite in WAL mode, 500 rows, query latency` | 77.019 | 76911.94 | 1690 | `codemode` (76.1ms) | **FAIL (Path Bug)** | Used `os.path.expanduser('%TEMP%')` which created literal `D:\code\Side_projects\ai\%TEMP%\jarvis_test\bench.sqlite` instead of `$env:TEMP\jarvis_test\bench.sqlite` (cleaned up). Also reported `~0.00 ms` due to `:.2f` rounding. |
| 94 | `first 25 primes whose digits sum to a prime` | 52.578 | 52536.55 | 1668 | `codemode` (10.8ms) | **PASS** | Exact 25 primes (`2, 3, 5, 7, 11, ..., 193`) computed in Python. |
| 95 | `SHA-256, SHA-512, BLAKE2b of sales.csv` | 71.066 | 70950.00 | 1682 | `codemode` | **PASS** | Computed all 3 hashes on `sales.csv`. |
| 96 | `parse nested JSON of 5 users -> Markdown table` | 93.980 | 93800.00 | 1677 | `codemode` | **PASS** | Normalized missing optional fields cleanly and sorted descending by score. |
| 97 | `solve 3x+2y-z=1, 2x-2y+4z=-2, -x+0.5y-z=0` | 86.916 | 86474.40 | 1708 | `codemode` (405.7ms) | **PASS** | Exact solution (`x=1, y=-2, z=-2`) via `numpy.linalg.solve`, verified by substitution. |
| 98 | `100,000 Monte Carlo rolls of two 6-sided dice` | 111.438 | 111269.63 | 1687 | `codemode` (139.0ms) | **PASS** | Real 100k simulation (`0.166600` vs `0.166667`, diff `0.000067`) with full sum distribution. |
| 99 | `50 MB io_bench.bin throughput & delete` | 212.542 | — | — | *(timed out >180s)* | **FAIL (Timeout)** | Exceeded 180s wall-clock timeout. |
| 100 | `YAML -> JSON & TOML in %TEMP%\jarvis_test\` | 182.435 | — | — | *(timed out >180s)* | **FAIL (Timeout)** | Exceeded 180s wall-clock timeout. |
| 101 | `duplicate lines & frequencies in 200-line dup.log` | 244.890 | — | — | *(timed out >180s)* | **FAIL (Timeout)** | Exceeded 180s wall-clock timeout. |
| 102 | `compound interest 50,000 INR @ 8.5% monthly 7 yrs` | 115.611 | 115513.75 | 1643 | `codemode` (38.5ms) | **PASS** | Exact year-by-year table (`₹90,461.61` at Year 7, independently verified). |
| 103 | `256-bit CSPRNG hex key + byte length & entropy` | 191.949 | — | — | *(timed out >180s)* | **FAIL (Timeout)** | Exceeded 180s wall-clock timeout. |
| 104 | `round-trip latency of memory_op & discover_tools` | 232.683 | — | — | *(timed out >180s)* | **FAIL (Timeout)** | Exceeded 180s wall-clock timeout. |
| 105 | `parse active crons from configs/CRONS.yaml` | 181.155 | — | — | *(streamed partial, hit 180s cap)* | **FAIL (Timeout)** | Hit 180s timeout while retrying YAML parsing. |

**Suite 7 Summary:**
- **Pass Rate:** 7/15 PASS (`#91`, `#94`, `#95`, `#96`, `#97`, `#98`, `#102`), 1/15 PARTIAL (`#92`), 7/15 FAIL (6 timeouts >180s, 1 `expanduser('%TEMP%')` literal-path bug `#93`).
- **Strength:** When `codemode` executes in 1 turn, all mathematical and Python computations are 100% exact with zero mental-math hallucinations.

---

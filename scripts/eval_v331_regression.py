r"""JARVIS v3.3.1 — 20-Prompt Live Regression Gate (ZERO MOCKS).

Usage:
  .\artifacts\venv\Scripts\python.exe scripts\eval_v331_regression.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
URL = "http://127.0.0.1:8000/api/chat/stream"


def _token() -> str:
    tok = str(os.environ.get("JARVIS_GATEWAY_TOKEN") or "").strip()
    if tok:
        return tok
    env_file = ROOT / ".env"
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip()
            if s.startswith("JARVIS_GATEWAY_TOKEN="):
                return s.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def _call_stream(
    prompt: str,
    session_id: str,
    idle_timeout: int = 120,
    max_wall_timeout: int = 480,
) -> dict:
    payload = {
        "session_id": session_id,
        "message": prompt,
        "mode": "auto",
        "plan_only": False,
        "effort": "fast",
        "auto_approve_caution": True,
    }
    headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
    tok = _token()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"

    req = urllib.request.Request(URL, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
    t0 = time.perf_counter()
    last_progress = t0
    tokens: list[str] = []
    done_ev: dict = {}
    errors: list = []
    try:
        with urllib.request.urlopen(req, timeout=idle_timeout) as resp:
            for raw in resp:
                now = time.perf_counter()
                if now - t0 > max_wall_timeout:
                    errors.append("hard_wall_timeout")
                    break
                if now - last_progress > idle_timeout:
                    errors.append("idle_progress_timeout")
                    break
                line = raw.decode("utf-8", errors="replace").strip()
                if line.startswith(": keepalive"):
                    last_progress = time.perf_counter()
                    continue
                if not line.startswith("data: "):
                    continue
                try:
                    ev = json.loads(line[6:])
                except json.JSONDecodeError:
                    continue
                ev_type = ev.get("type")
                if ev_type in {"token", "tool_start", "tool_done", "thinking", "done"}:
                    last_progress = time.perf_counter()
                if ev_type == "token":
                    tokens.append(str(ev.get("text") or ""))
                elif ev_type == "done":
                    done_ev = ev
                elif ev_type == "error":
                    errors.append(ev)
    except Exception as exc:  # noqa: BLE001
        errors.append(str(exc))

    elapsed = round(time.perf_counter() - t0, 2)
    resp_text = str(done_ev.get("response") or "".join(tokens)).strip()
    timings = done_ev.get("timings") or {}
    steps = done_ev.get("steps") or []
    return {
        "elapsed_s": elapsed,
        "cache_n": timings.get("llm_cache_n"),
        "tools": [s.get("tool") for s in steps],
        "steps": steps,
        "errors": errors,
        "response": resp_text,
    }


def _is_raw_json(txt: str) -> bool:
    s = txt.strip()
    return s.startswith("{") and any(k in s for k in ('"ok":', '"stdout":', '"snapshot":'))


def main() -> int:
    temp_dir = Path(os.environ.get("TEMP", os.environ.get("TMP", "."))) / "jarvis_test"
    temp_dir.mkdir(parents=True, exist_ok=True)
    repo_literal_temp = ROOT / "%TEMP%"

    cases = [
        ("1", "#1 hello (warm)", "hello", "reg:1"),
        ("2", "#4 TCP vs UDP", "explain the difference between TCP and UDP in 3 crisp bullet points.", "reg:2"),
        ("3", "#5 17*24+89-45", "what is 17 * 24 + 89 - 45? show the steps.", "reg:3"),
        ("4", "#8 Bengali backup", "আমার কম্পিউটারের ব্যাকআপ নেওয়ার ৩টা সহজ নিয়ম বাংলায় বলো।", "reg:4"),
        ("5", "#10 Big-O search vs map", "what is the Big-O time complexity of binary search vs. hash map lookup?", "reg:5"),
        ("6", "#19 C:/D: disk space", "check free and used disk space on both C: and D: drives.", "reg:6"),
        ("7", "#21 CPU/cores/load/uptime", "show my CPU model, core count, current CPU load percentage, and system uptime.", "reg:7"),
        ("8", "#30 Docker/SSH/WireGuard services", "check which Windows services related to Docker, SSH, or WireGuard exist and their current status.", "reg:8"),
        ("9a", "#31 create hello.txt", 'create the folder %TEMP%\\jarvis_test and write "JARVIS_V33_READY" into %TEMP%\\jarvis_test\\hello.txt, then read it back to verify.', "reg:9"),
        ("9b", "#32 append + SHA256", "append a timestamped second line to %TEMP%\\jarvis_test\\hello.txt and show the SHA-256 hash of the file.", "reg:9"),
        ("9c", "#33 replace READY->VERIFIED", 'replace "READY" with "VERIFIED" in %TEMP%\\jarvis_test\\hello.txt and show a unified diff of what changed.', "reg:9"),
        ("10", "#40 clipboard test", 'copy the text "JARVIS_CLIPBOARD_TEST_2026" to my Windows clipboard and read the clipboard back to confirm.', "reg:10"),
        ("11", "#47 USD to INR", "what is the current USD to INR exchange rate today?", "reg:11"),
        ("12", "#61 download VS Code Insiders", "download visual studio code insiders", "reg:12"),
        ("13", "#63 HN top 5 stories", "open https://news.ycombinator.com in the browser and extract the top 5 story titles with their URLs and point counts.", "reg:13"),
        ("14", "#67 llama.cpp releases", "open https://github.com/ggml-org/llama.cpp/releases in the browser and extract the latest release tag name and asset count.", "reg:14"),
        ("15", "#70 checkboxes", "open https://the-internet.herokuapp.com/checkboxes in the browser, check both checkboxes, and confirm both are checked.", "reg:15"),
        ("16", "#74 javascript_error", "open https://the-internet.herokuapp.com/javascript_error in the browser and inspect the browser console/network log to report the exact JS error.", "reg:16"),
        ("17", "#77 nonexistent macro", "run the compiled web macro test_quotes_macro and report how many LLM calls it used and how long it took.", "reg:17"),
        ("18", "#88 httpbin headers", "open https://httpbin.org/headers in research profile mode and confirm no personal cookies or automation flags leaked.", "reg:18"),
        ("19a", "#91 Shannon entropy", 'using Python in codemode, compute the exact Shannon entropy (to 6 decimal places) of the string "JARVIS_V33_AUTONOMOUS_BRAIN".', "reg:19a"),
        ("19b", "#93 bench.sqlite WAL", "create an SQLite database at %TEMP%\\jarvis_test\\bench.sqlite in WAL mode, insert 500 records, run an indexed aggregation query, and return the query latency in ms.", "reg:19b"),
        ("20", "#102 compound interest", "calculate compound interest monthly for 50,000 INR at 8.5% annual rate over 7 years and output a year-by-year table.", "reg:20"),
    ]

    only = set(sys.argv[1].split(",")) if len(sys.argv) > 1 else None
    passed = 0
    total = 0
    results = []
    for key, label, prompt, sid in cases:
        if only and key not in only:
            continue
        total += 1
        res = _call_stream(prompt, sid, idle_timeout=120, max_wall_timeout=480)
        rtxt = res["response"]
        rl = rtxt.lower()
        ok = True
        note = ""
        if res["errors"] or "Unified agent error:" in rtxt or _is_raw_json(rtxt):
            ok = False
            note = f"err/raw_json: {res['errors'] or rtxt[:80]}"
        elif key == "1":
            ok = len(res["tools"]) == 0 and res["elapsed_s"] < 8.0 and (res["cache_n"] or 0) > 1000
        elif key == "2":
            ok = len(res["tools"]) == 0 and "tcp" in rl and "udp" in rl
        elif key == "3":
            ok = len(res["tools"]) == 0 and "452" in rtxt
        elif key == "4":
            ok = len(res["tools"]) == 0
        elif key == "5":
            ok = len(res["tools"]) == 0 and "log" in rl
        elif key == "9c":
            hf = temp_dir / "hello.txt"
            ok = hf.is_file() and "VERIFIED" in hf.read_text(encoding="utf-8", errors="replace") and not repo_literal_temp.exists()
            if not ok:
                note = f"file_ok={hf.is_file()}, repo_temp={repo_literal_temp.exists()}"
        elif key == "10":
            cb = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Clipboard"], capture_output=True, text=True).stdout.strip()
            ok = cb == "JARVIS_CLIPBOARD_TEST_2026"
            if not ok:
                note = f"clipboard={cb[:40]!r}"
        elif key == "11":
            ok = "web_search" in res["tools"] and "http" in rl
        elif key == "17":
            ok = "0.06" not in rtxt and ("not" in rl or "no " in rl or "exist" in rl or "fail" in rl or "error" in rl)
        elif key == "18":
            ok = "cannot verify" not in rl and ("host" in rl or "user-agent" in rl or "accept" in rl or "header" in rl)
        elif key == "19a":
            ok = "3.708048" in rtxt
        elif key == "19b":
            bf = temp_dir / "bench.sqlite"
            ok = bf.is_file() and not repo_literal_temp.exists()
            if not ok:
                note = f"bench_exists={bf.is_file()}, repo_temp={repo_literal_temp.exists()}"
        elif key == "20":
            ok = "90,461.61" in rtxt or "90461.61" in rtxt

        if ok:
            passed += 1
        status = "PASS" if ok else "FAIL"
        print(f"[{key:>3}] {status} | {res['elapsed_s']:>6.2f}s | cache_n={res['cache_n']} | tools={res['tools']} | {label} {note}", flush=True)
        results.append((key, label, status, res["elapsed_s"], res["cache_n"], res["tools"], rtxt[:120], note))

    print(f"\nSUMMARY: {passed}/{total} PASSED", flush=True)
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())

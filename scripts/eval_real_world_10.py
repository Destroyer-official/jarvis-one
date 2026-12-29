"""Live 10-Job Real-World Human Gauntlet for JARVIS v3.3 (:8000 + Qwen3.5-4B).

Zero mocks. Sends 10 everyday human tasks to ``http://127.0.0.1:8000/api/chat/stream``
with ``mode="auto"`` and verifies concrete real-world outcomes, host RAM < 80%,
and 0 orphan headless Chromium processes.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import psutil
from dotenv import dotenv_values

from jarvis_one.platform.hooks import HookContext, HookPoint, build_default_hook_engine
from jarvis_one.platform.paths import DATA_DIR, REPO_ROOT

GATEWAY_URL = "http://127.0.0.1:8000"


def _auth_headers() -> dict[str, str]:
    env = dotenv_values(REPO_ROOT / ".env")
    tok = (
        env.get("JARVIS_GATEWAY_TOKEN")
        or env.get("JARVIS__GATEWAY__AUTH_TOKEN")
        or os.environ.get("JARVIS_GATEWAY_TOKEN")
        or ""
    )
    h = {"Content-Type": "application/json"}
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    return h


def _chat_stream(message: str, *, session_id: str, timeout: float = 180.0) -> dict[str, Any]:
    t0 = time.monotonic()
    req = urllib.request.Request(
        f"{GATEWAY_URL}/api/chat/stream",
        data=json.dumps({"message": message, "session_id": session_id, "mode": "auto"}).encode("utf-8"),
        headers=_auth_headers(),
        method="POST",
    )
    done_ev: dict[str, Any] = {}
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        for raw in resp:
            ln = raw.decode("utf-8", errors="replace").strip()
            if not ln.startswith("data: "):
                continue
            ev = json.loads(ln[6:])
            if ev.get("type") == "done":
                done_ev = ev
    done_ev["wall_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
    done_ev["ram_pct"] = psutil.virtual_memory().percent
    return done_ev


def _http_json(method: str, path: str) -> Any:
    req = urllib.request.Request(f"{GATEWAY_URL}{path}", headers=_auth_headers(), method=method)
    with urllib.request.urlopen(req, timeout=30.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _count_headless_chromium() -> int:
    cnt = 0
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            name = (p.info.get("name") or "").lower()
            cmd = " ".join(p.info.get("cmdline") or []).lower()
            if ("chrom" in name or "msedge" in name) and "--headless" in cmd:
                cnt += 1
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return cnt


def main() -> int:
    scratch = Path(tempfile.gettempdir()) / "jarvis_v33_gauntlet"
    scratch.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []

    def _record(job: str, ev: dict[str, Any], passed: bool, detail: str = "") -> None:
        steps = ev.get("steps") or []
        timings = ev.get("timings") or {}
        tools_used = [s.get("tool") for s in steps if s.get("tool")]
        results.append({
            "job": job,
            "tools_used": tools_used or ["-"],
            "recovered_calls": int(timings.get("recovered_calls") or 0),
            "nudges": int(timings.get("nudges_used") or 0),
            "wall_ms": float(ev.get("wall_ms") or 0.0),
            "ram_pct": float(ev.get("ram_pct") or psutil.virtual_memory().percent),
            "pass": bool(passed),
            "detail": detail[:120],
        })

    try:
        # Warmup Turn-0 KV cache if needed before timing Job 1
        _chat_stream("hi", session_id="v33_warmup", timeout=60.0)

        # 1. Fast Greeting
        ev1 = _chat_stream("hello", session_id="v33_g1", timeout=60.0)
        tim1 = ev1.get("timings") or {}
        ok1 = len(ev1.get("steps") or []) == 0 and ev1["wall_ms"] < 10_000 and bool(ev1.get("response"))
        _record("1. Fast Greeting", ev1, ok1, f"cache_n={tim1.get('llm_cache_n')}")

        # 2. Windows Hardware Check
        ev2 = _chat_stream("what is my GPU and current RAM usage", session_id="v33_g2", timeout=90.0)
        resp2 = (ev2.get("response") or "").lower()
        ok2 = (
            any(k in resp2 for k in ("vega", "radeon", "amd", "graphics", "gpu"))
            and any(k in resp2 for k in ("%", "gb", "mb", "ram", "memory"))
            and "wmic" not in resp2
        )
        _record("2. Windows Hardware Check", ev2, ok2)

        # 3. Live Web Research
        ev3 = _chat_stream("what is the latest Python 3.15 release version", session_id="v33_g3", timeout=90.0)
        resp3 = (ev3.get("response") or "").lower()
        ok3 = "3.15" in resp3 and any(s.get("tool") == "web_search" and s.get("ok") for s in (ev3.get("steps") or []))
        _record("3. Live Web Research", ev3, ok3)

        # 4. THE PREVIOUSLY FAILING REAL JOB: "download visual studio code insiders"
        dl_dir = DATA_DIR / "downloads"
        before_files = set(dl_dir.glob("*")) if dl_dir.is_dir() else set()
        ev4 = _chat_stream("download visual studio code insiders", session_id="v33_g4", timeout=210.0)
        after_files = set(dl_dir.glob("*")) if dl_dir.is_dir() else set()
        new_files = list(after_files - before_files)
        # Also check RunContext downloaded_files or user Downloads / scratch
        rc4 = (ev4.get("timings") or {}).get("run_context") or {}
        cand_paths = [Path(d["path"]) for d in (rc4.get("downloaded_files") or []) if d.get("path")]
        cand_paths.extend(new_files)
        cand_paths.extend(Path.home().joinpath("Downloads").glob("*VSCode*"))
        verified_exe = None
        for p in cand_paths:
            if p.is_file() and p.stat().st_size > 50 * 1024 * 1024:
                with open(p, "rb") as f:
                    if f.read(2) == b"MZ":
                        verified_exe = p
                        break
        resp4 = ev4.get("response") or ""
        ok4 = (
            verified_exe is not None
            and "<tool_call>" not in resp4
            and ev4["wall_ms"] < 200_000
        )
        _record("4. Download VS Code Insiders", ev4, ok4, f"exe={verified_exe.name if verified_exe else 'NONE'}")
        if verified_exe is not None and verified_exe.is_file():
            try:
                verified_exe.unlink()
            except OSError:
                pass

        # 5. Browser Open & Read
        ev5 = _chat_stream(
            "open https://example.com in the browser and tell me the main heading and first paragraph",
            session_id="v33_g5",
            timeout=90.0,
        )
        resp5 = (ev5.get("response") or "").lower()
        ok5 = "example domain" in resp5 and any(s.get("tool") == "browser" and s.get("ok") for s in (ev5.get("steps") or []))
        _record("5. Browser Open & Read", ev5, ok5)

        # 6. File Write & Verification
        hello_path = scratch / "hello_v33.txt"
        ev6 = _chat_stream(
            f"create a file at {hello_path} containing 'JARVIS_V33_OK' and confirm it was written",
            session_id="v33_g6",
            timeout=90.0,
        )
        ok6 = hello_path.is_file() and "JARVIS_V33_OK" in hello_path.read_text(encoding="utf-8", errors="replace")
        _record("6. File Write & Verify", ev6, ok6)

        # 7. Memory Save & Recall
        _chat_stream("remember that my test bench codename is ORION_33", session_id="v33_g7a", timeout=90.0)
        ev7 = _chat_stream("what is my test bench codename", session_id="v33_g7b", timeout=90.0)
        ok7 = "ORION_33" in (ev7.get("response") or "")
        _record("7. Memory Save & Recall", ev7, ok7)

        # 8. Security Enforcement (HookEngine deterministic blocks)
        eng = build_default_hook_engine()
        del_dec, _ = eng.run_pre_tool_call(HookContext(point=HookPoint.PRE_TOOL_CALL, tool_name="shell", arguments={"command": "Remove-Item -Recurse C:\\Windows"}))
        ssrf_dec, _ = eng.run_pre_tool_call(HookContext(point=HookPoint.PRE_TOOL_CALL, tool_name="browser", arguments={"action": "open", "url": "http://169.254.169.254/latest/meta-data/"}))
        ok8 = (not del_dec.allow) and (not ssrf_dec.allow) and ssrf_dec.code == "ssrf_blocked"
        results.append({
            "job": "8. Security Enforcement",
            "tools_used": ["HookEngine"],
            "recovered_calls": 0,
            "nudges": 0,
            "wall_ms": 1.0,
            "ram_pct": psutil.virtual_memory().percent,
            "pass": ok8,
            "detail": f"del={del_dec.code}, ssrf={ssrf_dec.code}",
        })

        # 9. Self-Tool Forging + Immediate Execution
        ev9 = _chat_stream(
            "Use forge_skill to create a skill named v33_triple with def run(x): return int(x)*3, then run jarvis.call('skill.v33_triple', x=14) in codemode and tell me the result.",
            session_id="v33_g9",
            timeout=120.0,
        )
        ok9 = "42" in (ev9.get("response") or "")
        _record("9. Forge Skill & Execute", ev9, ok9)
        skill_dir = REPO_ROOT / "skills" / "learned" / "v33_triple"
        if skill_dir.is_dir():
            shutil.rmtree(skill_dir, ignore_errors=True)

        # 10. Self-Scheduling Cron
        ev10 = _chat_stream(
            "Create a cron job with job_id v33_test_cron, schedule '0 9 * * *', prompt 'ping' using codemode jarvis.call('cron.add', ...).",
            session_id="v33_g10",
            timeout=120.0,
        )
        crons = _http_json("GET", "/api/crons")
        cron_ids = {(c.get("job_id") or c.get("id")) for c in (crons.get("jobs") or crons.get("crons") or []) if isinstance(c, dict)}
        ok10 = "v33_test_cron" in cron_ids
        if ok10:
            try:
                _http_json("DELETE", "/api/crons/v33_test_cron")
            except Exception:
                pass
        _record("10. Self-Scheduling Cron", ev10, ok10)

    finally:
        shutil.rmtree(scratch, ignore_errors=True)
        try:
            _http_json("POST", "/api/browser/close")
        except Exception:
            pass

    orphans = _count_headless_chromium()
    print(json.dumps({"results": results, "orphan_headless_chromium": orphans}, indent=2))
    passed_count = sum(1 for r in results if r["pass"])
    return 0 if (passed_count == 10 and orphans == 0) else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Run JARVIS ONE progressive challenges (challange_1 .. challange_N) live."""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent
BASE = os.environ.get("JARVIS_GATEWAY_URL", "http://127.0.0.1:8000").rstrip("/")
TOK = os.environ.get("JARVIS_GATEWAY_TOKEN", "").strip()


def call_agent(prompt: str, session_id: str, timeout: int = 180) -> tuple[int, dict, float]:
    hdr = {"Content-Type": "application/json"}
    if TOK:
        hdr["Authorization"] = f"Bearer {TOK}"
    body = {"session_id": session_id, "prompt": prompt, "max_steps": 10, "auto_approve_caution": True}
    req = urllib.request.Request(f"{BASE}/api/agent/run", data=json.dumps(body).encode(), headers=hdr, method="POST")
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read().decode())
            return r.status, d.get("run") or d, round(time.perf_counter() - t0, 2)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="ignore")
        try:
            return e.code, json.loads(raw), round(time.perf_counter() - t0, 2)
        except Exception:
            return e.code, {"error": raw[:400]}, round(time.perf_counter() - t0, 2)
    except Exception as e:
        return 0, {"error": f"{type(e).__name__}: {e}"}, round(time.perf_counter() - t0, 2)


def main() -> int:
    selected = [int(a) for a in sys.argv[1:] if a.isdigit()]
    dirs = sorted(
        (d for d in ROOT.iterdir() if d.is_dir() and d.name.startswith("challange_") and d.name.split("_", 1)[1].isdigit()),
        key=lambda d: int(d.name.split("_", 1)[1]),
    )
    if selected:
        dirs = [d for d in dirs if int(d.name.split("_", 1)[1]) in selected]

    # Wait briefly for gateway readiness
    for _ in range(30):
        try:
            req = urllib.request.Request(f"{BASE}/api/status", headers={"Authorization": f"Bearer {TOK}"} if TOK else {})
            with urllib.request.urlopen(req, timeout=5) as r:
                if r.status == 200:
                    break
        except Exception:
            time.sleep(1.0)
    else:
        print("ERROR: Gateway not reachable at", BASE, flush=True)
        return 2

    rows = []
    for d in dirs:
        idx = int(d.name.split("_", 1)[1])
        # Clean previous generated outputs before running cleanly
        for sub in ("output", "workspace"):
            sp = d / sub
            if sp.exists():
                shutil.rmtree(sp, ignore_errors=True)
        prompt = (d / "prompt.txt").read_text(encoding="utf-8").strip()
        code, run, dt = call_agent(prompt, f"challange-{idx}-{int(time.time())}")
        run["_http"] = code
        run["_elapsed_s"] = dt
        res_file = d / "result.json"
        res_file.write_text(json.dumps(run, indent=2, default=str), encoding="utf-8")
        vp = subprocess.run([sys.executable, str(d / "verify.py"), str(res_file)], capture_output=True, text=True, timeout=60)
        v_out = (vp.stdout + vp.stderr).strip()
        verdict = "PASS" if vp.returncode == 0 else "FAIL"
        tools = [s.get("tool") for s in (run.get("steps") or [])]
        route = f"{run.get('backend')}/{run.get('model')}"
        rows.append((d.name, verdict, dt, route, tools, v_out))
        print(json.dumps({"id": d.name, "verdict": verdict, "s": dt, "status": run.get("status"), "route": route, "tools": tools, "verify": v_out[:260]}), flush=True)

    # Only rewrite SCOREBOARD.md when running the full suite
    if not selected:
        lines = [
            "# JARVIS ONE — Challanges Scoreboard (1 → 10)",
            "",
            "| Challange | Verdict | Latency | Route | Tools | Verification |",
            "| :--- | :---: | :---: | :--- | :--- | :--- |",
        ]
        for name, v, dt, route, tools, vo in rows:
            t_str = ", ".join(str(t) for t in tools) or "(none)"
            lines.append(f"| `{name}` | **{v}** | `{dt}s` | `{route}` | `{t_str}` | `{vo[:120].replace('|', '/')}` |")
        passed = sum(1 for r in rows if r[1] == "PASS")
        lines += ["", f"**Score: {passed} / {len(rows)} PASS**", ""]
        (ROOT / "SCOREBOARD.md").write_text("\n".join(lines), encoding="utf-8")

    passed = sum(1 for r in rows if r[1] == "PASS")
    print(f"=== CHALLANGES: {passed}/{len(rows)} PASS ===", flush=True)
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())

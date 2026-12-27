import json, re, sys
run = json.loads(open(sys.argv[1], encoding="utf-8").read())
ans = str(run.get("final_answer") or "")
tools = [s.get("tool") for s in (run.get("steps") or [])]
proc_lines = [ln for ln in ans.splitlines() if ln.strip().startswith("- ") and "PID" in ln]
checks = {
    "http_200": run.get("_http") == 200,
    "completed": run.get("status") == "completed",
    "numeric_cpu": bool(re.search(r"CPU:\s*\d+(?:\.\d+)?%", ans)) and "None%" not in ans,
    "numeric_ram": bool(re.search(r"RAM:\s*\d+(?:\.\d+)?%", ans)),
    "top_3_procs": len(proc_lines) >= 3,
    "used_both_tools": "system.info" in tools and "system.processes" in tools,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "proc_count": len(proc_lines)}))
sys.exit(0 if ok else 1)

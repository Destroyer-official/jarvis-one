import json, re, sys
run = json.loads(open(sys.argv[1], encoding="utf-8").read())
ans = str(run.get("final_answer") or "")
checks = {
    "http_200": run.get("_http") == 200,
    "completed": run.get("status") == "completed",
    "has_cpu": "cpu" in ans.lower(),
    "has_ram": "ram" in ans.lower() or "memory" in ans.lower(),
    "has_c_drive": "C:" in ans,
    "has_d_drive": "D:" in ans,
    "fast_under_5s": float(run.get("_elapsed_s") or 999) < 5.0,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks}))
sys.exit(0 if ok else 1)

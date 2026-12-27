import json, sys
run = json.loads(open(sys.argv[1], encoding="utf-8").read())
ans = str(run.get("final_answer") or "")
tools = [s.get("tool") for s in (run.get("steps") or [])]
checks = {
    "http_200": run.get("_http") == 200,
    "completed": run.get("status") == "completed",
    "zero_tools": len(tools) == 0,
    "has_name": "shantanu" in ans.lower(),
    "has_lang": "python" in ans.lower(),
    "no_canned_echo": "ready to respond" not in ans.lower(),
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks}))
sys.exit(0 if ok else 1)

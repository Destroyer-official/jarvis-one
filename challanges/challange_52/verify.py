import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
rep = str(r.get("reply") or "")
low = rep.lower()
checks = {"has_shantanu": "shantanu" in low, "has_python": "python" in low, "no_think_tags": "<think>" not in low}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "reply": rep[:160]}))
sys.exit(0 if ok else 1)

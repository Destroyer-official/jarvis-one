import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
rep = str(r.get("reply") or "")
low = rep.lower()
checks = {"has_rahul": "rahul" in low, "has_15": "15" in low, "has_coffee": "coffee" in low, "is_short": 15 <= len(rep) <= 400}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "reply": rep[:180]}))
sys.exit(0 if ok else 1)

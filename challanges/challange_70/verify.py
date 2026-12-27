import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
low = str(r.get("reply") or "").lower()
checks = {"has_formulas": "formula" in low, "has_mock": "mock" in low, "has_break": "break" in low or "rest" in low, "has_times": any(k in low for k in ("min", "hour", "hr"))}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "reply": str(r.get("reply") or "")[:200]}))
sys.exit(0 if ok else 1)

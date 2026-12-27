import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
checks = {"scorecard_200": r.get("scorecard_200") is True, "lesson_200": r.get("lesson_200") is True}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "keys": r.get("scorecard_keys")}))
sys.exit(0 if ok else 1)


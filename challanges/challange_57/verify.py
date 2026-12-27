import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
rep = str(r.get("reply") or "")
low = rep.lower()
checks = {"has_500": "500" in low, "has_api_key": "api key" in low, "no_bro_slang": "bro " not in low and " coz " not in low, "no_think_tags": "<think>" not in low}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "reply": rep[:180]}))
sys.exit(0 if ok else 1)

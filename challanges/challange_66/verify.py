import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
low = str(r.get("reply") or "").lower()
checks = {"mentions_get_or_try_or_in": any(k in low for k in (".get(", "try:", "keyerror", "in data", "in obj", "in d")), "mentions_user_id": "user_id" in low}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "reply": str(r.get("reply") or "")[:180]}))
sys.exit(0 if ok else 1)

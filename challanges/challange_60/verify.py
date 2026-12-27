import datetime, json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
rep = str(r.get("reply") or "")
now = datetime.datetime.now()
checks = {"under_500ms": float(r.get("ms") or 9999) < 500.0, "has_year_or_time": (str(now.year) in rep) or (":" in rep)}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "ms": r.get("ms"), "reply": rep[:120]}))
sys.exit(0 if ok else 1)

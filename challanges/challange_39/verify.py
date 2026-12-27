import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
checks = {"brief_ok": r.get("brief_is_dict") is True, "maint_ok": r.get("maint_is_dict") is True, "maint_under_5s": float(r.get("maint_ms") or 99999) < 5000.0}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "ms": r.get("maint_ms"), "keys": r.get("maint_keys")}))
sys.exit(0 if ok else 1)


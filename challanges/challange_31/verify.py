import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
checks = {k: r.get(k) is True for k in ("created_ok", "list_had_job", "get_ok", "toggled_off", "deleted_ok", "empty_after", "store_exists")}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks}))
sys.exit(0 if ok else 1)


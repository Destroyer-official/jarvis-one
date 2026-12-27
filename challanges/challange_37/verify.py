import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
checks = {k: r.get(k) is True for k in ("same_session_recalled", "isolated_no_leak", "cross_session_recalled")}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks}))
sys.exit(0 if ok else 1)


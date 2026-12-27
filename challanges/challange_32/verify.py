import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
checks = {"started": r.get("started") is True, "event_detected": r.get("event_detected") is True, "stopped_ok": r.get("stopped_ok") is True}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "events": r.get("event_count")}))
sys.exit(0 if ok else 1)


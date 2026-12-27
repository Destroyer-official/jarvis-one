import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
checks = {"hits_ge_4": int(r.get("hits") or 0) >= 4, "avg_under_50ms": r.get("avg_ms") is not None and float(r["avg_ms"]) < 50.0}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "hits": r.get("hits"), "avg_ms": r.get("avg_ms")}))
sys.exit(0 if ok else 1)

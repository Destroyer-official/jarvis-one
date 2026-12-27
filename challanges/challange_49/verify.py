import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
checks = {
    "warm_200": r.get("warm_200") is True,
    "warm_under_250ms": float(r.get("warm_ms") or 9999) < 250.0,
    "burst_all_200": r.get("burst_all_200") is True,
    "after_abort_200": r.get("after_abort_200") is True,
    "after_abort_under_300ms": float(r.get("after_abort_ms") or 9999) < 300.0,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "warm_ms": r.get("warm_ms"), "after_ms": r.get("after_abort_ms")}))
sys.exit(0 if ok else 1)


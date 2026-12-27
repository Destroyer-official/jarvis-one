import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
low = str(r.get("reply") or "").lower()
checks = {"has_cpu": "cpu" in low, "has_ram": "ram" in low or "memory" in low, "has_c": "c:" in low or "c drive" in low, "has_d": "d:" in low or "d drive" in low}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "reply": str(r.get("reply") or "")[:180]}))
sys.exit(0 if ok else 1)

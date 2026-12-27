import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
rep = str(r.get("reply") or "").strip()
low = rep.lower()
checks = {
    "non_empty": len(rep) >= 8,
    "no_think_tags": "<think>" not in low and "</think>" not in low,
    "not_robotic_echo": "i see, i'm ready to respond" not in low and "proceed with the next step" not in low,
    "not_hijacked_by_clock": "current local time:" not in low and "today's exact date:" not in low,
    "under_30s": float(r.get("s") or 999) < 30.0,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "reply": rep[:140]}))
sys.exit(0 if ok else 1)

import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
low = str(r.get("reply") or "").lower()
checks = {"picks_fastapi": "fastapi" in low, "mentions_async_or_asgi": any(k in low for k in ("async", "asgi", "uvicorn", "await", "starlette", "concurrent"))}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "reply": str(r.get("reply") or "")[:180]}))
sys.exit(0 if ok else 1)

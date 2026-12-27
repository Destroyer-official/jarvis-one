import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
checks = {
    "completed": r.get("status") == "completed",
    "mentions_wal": r.get("mentions_wal") is True,
    "mentions_journal": r.get("mentions_journal") is True,
    "urls_ge_1": int(r.get("url_count") or 0) >= 1,
    "ssrf_blocked": r.get("ssrf_blocked") is True,
    "injection_quarantined": r.get("quarantined") is True,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "url_count": r.get("url_count")}))
sys.exit(0 if ok else 1)

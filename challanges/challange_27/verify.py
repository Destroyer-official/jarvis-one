import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
checks = {
    "research_has_url": int(r.get("url_count") or 0) >= 1,
    "research_mentions_entropy": r.get("mentions_entropy") is True,
    "ast_rejects_dangerous": r.get("ast_rejects_all") is True,
    "forge_ok": r.get("forge_ok") is True,
    "validation_ok": r.get("validation_ok") is True,
    "plugin_py_exists": r.get("created_py") is True,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "err": r.get("err")}))
sys.exit(0 if ok else 1)


import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
checks = {
    "file_found": bool(r.get("es_found") or r.get("py_fallback_found")),
    "code_graph_found": r.get("code_graph_found") is True,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "es_present": r.get("es_present"), "es_ms": r.get("es_ms"), "py_ms": r.get("py_ms")}))
sys.exit(0 if ok else 1)


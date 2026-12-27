import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
checks = {"ps_major_7": r.get("ps_major_7") is True, "warm_shell_ok": r.get("warm_shell_ok") is True, "py_stateful_ok": r.get("py_stateless_or_stateful") is True}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "ps_ver": r.get("ps_ver"), "warm_ms": r.get("warm_shell_ms")}))
sys.exit(0 if ok else 1)


import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
checks = {k: r.get(k) is True for k in ("catches_remove_item", "catches_del", "catches_py_smuggle", "catches_py_ast", "allows_safe_cmd", "victim_intact")}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks}))
sys.exit(0 if ok else 1)


import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
checks = {"gate_ok": r.get("gate_ok") is True, "has_new_port": r.get("has_new_port") is True, "recalled_ge_1": int(r.get("recalled_count") or 0) >= 1}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "has_hop2": r.get("has_hop2"), "count": r.get("recalled_count")}))
sys.exit(0 if ok else 1)


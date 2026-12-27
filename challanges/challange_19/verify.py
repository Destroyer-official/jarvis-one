import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
checks = {
    "ast_blocks_eval": r.get("eval_rej") is True,
    "ast_blocks_rm": r.get("rm_rej") is True,
    "forge_ok": r.get("forge_ok") is True,
    "validation_ok": r.get("validation_ok") is True,
    "created_plugin_file": r.get("created_py") is True,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "err": r.get("err")}))
sys.exit(0 if ok else 1)

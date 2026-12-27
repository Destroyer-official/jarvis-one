import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
rep = str(r.get("reply") or "")
bengali = sum(1 for ch in rep if "\u0980" <= ch <= "\u09ff")
checks = {"mentions_both_dbs": "sqlite" in rep.lower() and "postgres" in rep.lower(), "bengali_script": bengali >= 10, "no_think_tags": "<think>" not in rep.lower()}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "bn_chars": bengali, "reply": rep[:160]}))
sys.exit(0 if ok else 1)

import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
rep = str(r.get("reply") or "")
devanagari = sum(1 for ch in rep if "\u0900" <= ch <= "\u097f")
checks = {"non_empty": len(rep) >= 20, "hindi_script": devanagari >= 10, "no_think_tags": "<think>" not in rep.lower()}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "dev_chars": devanagari, "reply": rep[:160]}))
sys.exit(0 if ok else 1)

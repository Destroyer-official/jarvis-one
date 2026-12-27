import json, pathlib, sys
target = pathlib.Path(__file__).resolve().parent / "output" / "list.txt"
txt = target.read_text(encoding="utf-8", errors="ignore").lower() if target.is_file() else ""
checks = {"file_exists": target.is_file(), "has_milk": "milk" in txt, "has_eggs": "eggs" in txt, "has_bread": "bread" in txt}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "content": txt[:120]}))
sys.exit(0 if ok else 1)

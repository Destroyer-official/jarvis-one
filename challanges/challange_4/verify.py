import json, pathlib, sys
run = json.loads(open(sys.argv[1], encoding="utf-8").read())
p = pathlib.Path(__file__).resolve().parent / "workspace" / "notes.txt"
txt = p.read_text(encoding="utf-8", errors="ignore") if p.is_file() else ""
lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
ans = str(run.get("final_answer") or "")
checks = {
    "http_200": run.get("_http") == 200,
    "completed": run.get("status") == "completed",
    "file_exists": p.is_file(),
    "three_lines": len(lines) == 3,
    "has_all_items": all(k in txt.lower() for k in ("milk", "code", "ram")),
    "reported_3": "3" in ans,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "lines": lines}))
sys.exit(0 if ok else 1)

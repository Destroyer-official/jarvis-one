import json, pathlib, sys
run = json.loads(open(sys.argv[1], encoding="utf-8").read())
p = pathlib.Path(__file__).resolve().parent / "output" / "summary.json"
data = {}
parse_ok = False
if p.is_file():
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        parse_ok = isinstance(data, dict)
    except Exception:
        pass
checks = {
    "http_200": run.get("_http") == 200,
    "completed": run.get("status") == "completed",
    "file_exists": p.is_file(),
    "valid_json": parse_ok,
    "error_count_5": data.get("error_count") == 5,
    "codes_exact": data.get("codes") == ["E101", "E204", "E500"],
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "disk": data}))
sys.exit(0 if ok else 1)

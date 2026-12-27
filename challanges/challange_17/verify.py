import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
checks = {
    "headings_ge_5": int(r.get("heading_count") or 0) >= 5,
    "import_json_ge_3": int(r.get("import_json_blocks") or 0) >= 3,
    "desktop_1440x900": r.get("desktop_size") == [1440, 900],
    "mobile_390x844": r.get("mobile_size") == [390, 844],
    "no_leftover_chromium": int(r.get("leftover_headless") or 0) == 0,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks}))
sys.exit(0 if ok else 1)

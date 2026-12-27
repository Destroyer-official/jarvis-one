import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
checks = {
    "shot_captured": bool(r.get("shot_size")) and r["shot_size"][0] >= 800,
    "yolo_available": (r.get("yolo") or {}).get("available") is True and (r.get("yolo") or {}).get("count", -1) >= 0,
    "rfdetr_available": (r.get("rfdetr") or {}).get("available") is True and (r.get("rfdetr") or {}).get("count", -1) >= 0,
    "omni_available": (r.get("omni") or {}).get("available") is True,
    "omni_found_icons": (r.get("omni") or {}).get("count", 0) >= 3,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "counts": {k: (r.get(k) or {}).get("count") for k in ("yolo", "rfdetr", "omni")}}))
sys.exit(0 if ok else 1)

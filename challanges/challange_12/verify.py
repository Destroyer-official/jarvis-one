import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
ocr_t = str(r.get("ocr_text") or "")
desc_t = str(r.get("desc_text") or "")
checks = {
    "ocr_available": r.get("ocr_avail") is True,
    "desc_available": r.get("desc_avail") is True,
    "ocr_exact_token": "JARVIS-2026-CH12" in ocr_t.upper().replace(" ", ""),
    "desc_nonempty": len(desc_t.strip()) >= 20,
    "no_think_tags": r.get("has_think") is False,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "ocr_sample": ocr_t[:120], "desc_sample": desc_t[:120]}))
sys.exit(0 if ok else 1)

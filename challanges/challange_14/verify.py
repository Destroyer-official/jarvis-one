import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
checks = {
    "notepad_typed": "CH14_MULTI_STEP_OK" in str(r.get("notepad_text") or ""),
    "calc1_5535": "5535" in str(r.get("calc1_text") or "").replace(",", ""),
    "calc2_5535": "5535" in str(r.get("calc2_text") or "").replace(",", ""),
    "replay_zero_llm": r.get("calc2_llm_calls") == 0,
    "replay_tier": r.get("calc2_tier") == "preact_replay",
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "c2_s": r.get("calc2_s"), "np": r.get("notepad_text")}))
sys.exit(0 if ok else 1)

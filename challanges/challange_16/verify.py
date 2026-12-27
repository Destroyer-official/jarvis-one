import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
checks = {
    "fast_nonempty": len(str(r.get("fast") or "").strip()) > 0,
    "lfm_chose_python": "exec_python" in str(r.get("lfm") or ""),
    "thinker_got_71": r.get("thinker_has_71") is True,
    "coder_rc_0": r.get("coder_rc") == 0,
    "coder_printed_71": "71" in str(r.get("coder_out") or ""),
    "brain_has_71": "71" in str(r.get("brain") or ""),
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "timings_s": r.get("timings_s")}))
sys.exit(0 if ok else 1)

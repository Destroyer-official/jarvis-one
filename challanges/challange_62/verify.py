import json, re, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
rep = str(r.get("reply") or "")
nums = [float(x) for x in re.findall(r"\b\d+(?:\.\d+)?\b", rep)]
has_4_min = any(3.8 <= n <= 4.6 for n in nums) or any(245 <= n <= 265 for n in nums)
checks = {"has_correct_estimate": has_4_min, "mentions_min_or_sec": "min" in rep.lower() or "sec" in rep.lower()}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "reply": rep[:180]}))
sys.exit(0 if ok else 1)

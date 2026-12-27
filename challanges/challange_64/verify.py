import json, re, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
rep = str(r.get("reply") or "")
urls = re.findall(r"https?://\S+", rep)
checks = {"mentions_python_3": "3." in rep, "has_url": len(urls) >= 1}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "urls": len(urls), "reply": rep[:180]}))
sys.exit(0 if ok else 1)

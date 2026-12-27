import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
rep = str(r.get("reply") or "")
low = rep.lower()
hinglish_markers = ("hai", "hain", "hota", "hoti", "kar", "nahi", "nhi", "aur", "mein", "me", "badal", "change", "sakte", "sakta", "bhai")
checks = {
    "mentions_list_tuple": "list" in low and "tuple" in low,
    "explains_mutability": any(k in low for k in ("mutable", "immutable", "badal", "change", "modify", "edit")),
    "hinglish_mirror": sum(1 for w in hinglish_markers if f" {w}" in f" {low}") >= 2,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "reply": rep[:200]}))
sys.exit(0 if ok else 1)

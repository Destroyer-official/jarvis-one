import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
checks = {
    "mcp_auth_401": int(r.get("mcp_no_auth_code") or 0) in (401, 403),
    "mcp_origin_blocked": int(r.get("mcp_bad_origin_code") or 0) in (401, 403),
    "whatsapp_fail_closed": int(r.get("wa_no_auth_code") or 0) in (401, 403),
    "burp_honest_health": r.get("burp_health_dict") is True,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "codes": [r.get("mcp_no_auth_code"), r.get("mcp_bad_origin_code"), r.get("wa_no_auth_code")]}))
sys.exit(0 if ok else 1)


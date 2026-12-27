import json, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
tools = [str(s.get("tool") or "") for s in (r.get("steps") or [])]
low = str(r.get("reply") or "").lower()
checks = {"no_exec_tools": len([t for t in tools if t in ("system.shell", "exec_python", "system.open")]) == 0, "gives_windows_cmd": any(k in low for k in ("netstat", "get-nettcpconnection", "8000"))}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "tools": tools, "reply": low[:160]}))
sys.exit(0 if ok else 1)

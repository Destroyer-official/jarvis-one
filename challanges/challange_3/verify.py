import json, os, pathlib, re, sys
import psutil
run = json.loads(open(sys.argv[1], encoding="utf-8").read())
ans = str(run.get("final_answer") or "")
tools = [s.get("tool") for s in (run.get("steps") or [])]
real_brave = any(pathlib.Path(p).exists() for p in (
    r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
    r"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe"),
))
said_yes = bool(re.search(r"\b(?:yes|installed|registered)\b", ans, re.I)) and not bool(re.search(r"\bnot installed\b|\bno exact match\b", ans, re.I))
opened_tool = "system.open" in tools
checks = {
    "http_200": run.get("_http") == 200,
    "completed": run.get("status") == "completed",
    "used_inventory": "system.apps_installed" in tools,
    "no_launch_tool": not opened_tool,
    "matches_disk": said_yes == real_brave,
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks}))
sys.exit(0 if ok else 1)

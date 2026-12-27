import json, pathlib, subprocess, sys
run = json.loads(open(sys.argv[1], encoding="utf-8").read())
exe = pathlib.Path(__file__).resolve().parent / "output" / "jq" / "jq.exe"
ver, calc = "", ""
if exe.is_file() and exe.stat().st_size > 100000:
    p1 = subprocess.run([str(exe), "--version"], capture_output=True, text=True, timeout=15)
    ver = (p1.stdout + p1.stderr).strip()
    p2 = subprocess.run([str(exe), ".x * .y"], input='{"x":7,"y":8}', capture_output=True, text=True, timeout=15)
    calc = p2.stdout.strip()
checks = {
    "http_200": run.get("_http") == 200,
    "completed": run.get("status") == "completed",
    "binary_exists": exe.is_file() and exe.stat().st_size > 100000,
    "version_ok": ver.startswith("jq-"),
    "functional_eval_56": calc == "56",
}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "ver": ver, "calc": calc}))
sys.exit(0 if ok else 1)

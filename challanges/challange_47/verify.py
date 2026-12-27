import json, pathlib, subprocess, sys
r = json.loads(open(sys.argv[1], encoding="utf-8").read())
out = pathlib.Path(__file__).resolve().parent / "output"
tst_p = out / "test_api_server.py"
pytest_ok = tst_p.is_file() and subprocess.run(
    [sys.executable, "-m", "pytest", "-q", str(tst_p), "--basetemp", str(out / ".pytest_tmp")],
    cwd=str(out), capture_output=True, text=True, timeout=30,
).returncode == 0
checks = {"pytest_rc_0": pytest_ok, "live_http_ok": r.get("live_http_ok") is True}
ok = all(checks.values())
print(json.dumps({"ok": ok, "checks": checks, "live_err": r.get("live_err")}))
sys.exit(0 if ok else 1)


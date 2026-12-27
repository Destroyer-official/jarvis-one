import json, pathlib, sys, time
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))
from jarvis_one.platform.warm_workers import WarmPythonWorker, WarmShellWorker

sw = WarmShellWorker()
pw = WarmPythonWorker()
try:
    t0 = time.perf_counter()
    s1 = sw.execute("$obj = [ordered]@{ps_major=$PSVersionTable.PSVersion.Major; ps_ver=$PSVersionTable.PSVersion.ToString(); ok=$true}; $obj | ConvertTo-Json -Compress")
    s1_ms = round((time.perf_counter() - t0) * 1000, 1)
    t1 = time.perf_counter()
    s2 = sw.execute("Write-Output 'WARM_OK'")
    s2_ms = round((time.perf_counter() - t1) * 1000, 1)
    p1 = pw.execute("x = 21 * 2\nprint(x)")
    p2 = pw.execute("print(x + 8)")
finally:
    sw.stop()
    pw.stop()

ps_out = str(s1.get("stdout") or "").strip()
ps_json = json.loads(ps_out) if ps_out.startswith("{") else {}
print(json.dumps({
    "_http": 200, "status": "completed", "backend": "warm_workers", "model": "pwsh+python",
    "steps": [{"tool": "warm_shell.pwsh7", "status": "done"}, {"tool": "warm_python.stateful", "status": "done"}],
    "ps_major_7": int(ps_json.get("ps_major") or 0) >= 7,
    "ps_ver": ps_json.get("ps_ver"),
    "warm_shell_ok": "WARM_OK" in str(s2.get("stdout") or ""),
    "warm_shell_ms": s2_ms,
    "py_stateless_or_stateful": "42" in str(p1.get("stdout") or "") and "50" in str(p2.get("stdout") or ""),
}))

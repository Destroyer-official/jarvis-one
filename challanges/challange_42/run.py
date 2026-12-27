import json, os, urllib.request

tok = os.environ.get("JARVIS_GATEWAY_TOKEN", "").strip()
hdr = {"Content-Type": "application/json", "Authorization": f"Bearer {tok}"} if tok else {"Content-Type": "application/json"}
def req(method, path, body=None, timeout=20):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request("http://127.0.0.1:8000" + path, data=data, headers=hdr, method=method)
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode())

c_sc, sc = req("GET", "/api/evolution/scorecard")
c_ls, ls = req("POST", "/api/evolution/lesson", {
    "pattern": "windows_pytest_acl",
    "root_cause": "Default Windows %TEMP%/pytest-of-user throws WinError 5.",
    "fix": "Pass --basetemp pointing at a writable directory inside cwd.",
    "source_run_id": "ch42_audit",
})
print(json.dumps({
    "_http": 200, "status": "completed", "backend": "gateway", "model": "evolution+reflexion",
    "steps": [{"tool": "evolution.scorecard", "status": "done"}, {"tool": "evolution.lesson", "status": "done"}],
    "scorecard_200": c_sc == 200 and isinstance(sc, dict) and bool(sc),
    "lesson_200": c_ls == 200 and isinstance(ls, dict),
    "scorecard_keys": sorted(sc.keys())[:10] if isinstance(sc, dict) else [],
}))

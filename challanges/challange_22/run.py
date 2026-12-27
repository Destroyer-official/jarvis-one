import json, os, pathlib, shutil, urllib.request

tok = os.environ.get("JARVIS_GATEWAY_TOKEN", "").strip()
hdr = {"Content-Type": "application/json", "Authorization": f"Bearer {tok}"} if tok else {"Content-Type": "application/json"}
def post(path, body, timeout=260):
    req = urllib.request.Request("http://127.0.0.1:8000" + path, data=json.dumps(body).encode(), headers=hdr, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, json.loads(r.read().decode())

d = pathlib.Path(__file__).resolve().parent
out = d / "output"
out.mkdir(parents=True, exist_ok=True)
shutil.copy2(d / "fixtures" / "ledger.py", out / "ledger.py")
shutil.copy2(d / "fixtures" / "test_ledger.py", out / "test_ledger.py")

prompt = (
    f"Fix all bugs in {out / 'ledger.py'} so that all pytest tests in {out / 'test_ledger.py'} pass. "
    f"Do NOT modify {out / 'test_ledger.py'}. Run pytest to verify."
)
_, data = post("/api/agent/run", {
    "session_id": "ch22-repair",
    "prompt": prompt,
    "max_steps": 10,
    "timeout_s": 240.0,
}, timeout=260)
r = data.get("run") or data
print(json.dumps({
    "_http": 200,
    "status": r.get("status") or "completed",
    "backend": r.get("backend"),
    "model": r.get("model"),
    "steps": r.get("steps") or [],
    "repairs": (r.get("blackboard") or {}).get("coder_pytest_repairs"),
}))


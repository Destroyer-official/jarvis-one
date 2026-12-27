import json, os, pathlib, socket, subprocess, sys, time, urllib.request

tok = os.environ.get("JARVIS_GATEWAY_TOKEN", "").strip()
hdr = {"Content-Type": "application/json", "Authorization": f"Bearer {tok}"} if tok else {"Content-Type": "application/json"}
def post(path, body, timeout=260):
    req = urllib.request.Request("http://127.0.0.1:8000" + path, data=json.dumps(body).encode(), headers=hdr, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, json.loads(r.read().decode())

out = pathlib.Path(__file__).resolve().parent / "output"
out.mkdir(parents=True, exist_ok=True)
srv_p = out / "api_server.py"
tst_p = out / "test_api_server.py"

pr = (
    f"In {out}, create api_server.py and test_api_server.py and run pytest.\n"
    "In api_server.py (stdlib http.server + urllib.parse + json ONLY):\n"
    "- Define create_server(host='127.0.0.1', port=0) returning a ThreadingHTTPServer.\n"
    "- GET /health -> 200 JSON {\"ok\": true}.\n"
    "- GET /sum?a=X&b=Y -> 200 JSON {\"sum\": int(X)+int(Y)}.\n"
    "- In test_api_server.py start server in a background thread on port=0, test /health and /sum?a=7&b=5 via urllib.request, then call server.shutdown()."
)
_, data = post("/api/agent/run", {"session_id": "ch47-api", "prompt": pr, "max_steps": 8, "timeout_s": 240.0}, timeout=260)
r = data.get("run") or data

# Live subprocess smoke test if created
live_ok = False
live_err = ""
if srv_p.is_file():
    code = (
        f"import json, sys, threading, urllib.request; sys.path.insert(0, r'{out}')\n"
        "from api_server import create_server\n"
        "srv = create_server('127.0.0.1', 0)\n"
        "port = srv.server_address[1]\n"
        "t = threading.Thread(target=srv.serve_forever, daemon=True); t.start()\n"
        "try:\n"
        "  h = json.loads(urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=5).read())\n"
        "  s = json.loads(urllib.request.urlopen(f'http://127.0.0.1:{port}/sum?a=7&b=5', timeout=5).read())\n"
        "  assert h.get('ok') is True and int(s.get('sum')) == 12, (h, s)\n"
        "  print('LIVE_HTTP_OK')\n"
        "finally:\n"
        "  srv.shutdown(); srv.server_close()\n"
    )
    lp = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=15)
    live_ok = lp.returncode == 0 and "LIVE_HTTP_OK" in lp.stdout
    live_err = (lp.stderr or lp.stdout).strip()[:200]

print(json.dumps({
    "_http": 200, "status": r.get("status") or "completed",
    "backend": r.get("backend"), "model": r.get("model"),
    "steps": r.get("steps") or [],
    "live_http_ok": live_ok, "live_err": live_err,
}))


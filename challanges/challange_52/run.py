import json, os, time, urllib.request
tok = os.environ.get("JARVIS_GATEWAY_TOKEN", "").strip()
hdr = {"Content-Type": "application/json", "Authorization": f"Bearer {tok}"} if tok else {"Content-Type": "application/json"}
t0 = time.perf_counter()
req = urllib.request.Request("http://127.0.0.1:8000/api/chat", data=json.dumps({"session_id": f"ch52-{int(time.time())}", "message": "hey whats my nam and fav coding lang again?", "mode": "auto"}).encode(), headers=hdr, method="POST")
with urllib.request.urlopen(req, timeout=60) as r:
    d = json.loads(r.read().decode())
dt = round(time.perf_counter() - t0, 2)
reply = str(d.get("response") or d.get("reply") or d.get("content") or "")
print(json.dumps({"_http": 200, "status": "completed", "backend": d.get("backend"), "model": d.get("model"), "steps": [], "reply": reply, "s": dt}))

import json, os, time, urllib.request
tok = os.environ.get("JARVIS_GATEWAY_TOKEN", "").strip()
hdr = {"Content-Type": "application/json", "Authorization": f"Bearer {tok}"} if tok else {"Content-Type": "application/json"}
sid = f"ch53-{int(time.time())}"
def send(msg):
    req = urllib.request.Request("http://127.0.0.1:8000/api/chat", data=json.dumps({"session_id": sid, "message": msg, "mode": "auto"}).encode(), headers=hdr, method="POST")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode())
d1 = send("I just bought a laptop with 16GB RAM for learning Rust.")
d2 = send("wait what language did I just say I'm learning?")
rep = str(d2.get("response") or d2.get("reply") or d2.get("content") or "")
print(json.dumps({"_http": 200, "status": "completed", "backend": d2.get("backend"), "model": d2.get("model"), "steps": [], "reply": rep}))

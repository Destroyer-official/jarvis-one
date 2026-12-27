import json, os, time, urllib.request
tok = os.environ.get("JARVIS_GATEWAY_TOKEN", "").strip()
hdr = {"Content-Type": "application/json", "Authorization": f"Bearer {tok}"} if tok else {"Content-Type": "application/json"}
msg = "I have 2 hours before my exam tonight. Give me a realistic 3-step study plan with times so I cover formulas, 1 mock test, and a quick break."
req = urllib.request.Request("http://127.0.0.1:8000/api/chat", data=json.dumps({"session_id": f"ch70-{int(time.time())}", "message": msg, "mode": "auto"}).encode(), headers=hdr, method="POST")
with urllib.request.urlopen(req, timeout=60) as r:
    d = json.loads(r.read().decode())
rep = str(d.get("response") or d.get("reply") or d.get("content") or "")
print(json.dumps({"_http": 200, "status": "completed", "backend": d.get("backend"), "model": d.get("model"), "steps": [], "reply": rep}))

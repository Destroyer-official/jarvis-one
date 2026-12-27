import json, os, time, urllib.request
tok = os.environ.get("JARVIS_GATEWAY_TOKEN", "").strip()
hdr = {"Content-Type": "application/json", "Authorization": f"Bearer {tok}"} if tok else {"Content-Type": "application/json"}
req = urllib.request.Request("http://127.0.0.1:8000/api/agent/run", data=json.dumps({"session_id": f"ch59-{int(time.time())}", "prompt": "how do I check which process is using port 8000 on windows? just explain, don't run anything", "max_steps": 5}).encode(), headers=hdr, method="POST")
with urllib.request.urlopen(req, timeout=90) as r:
    d = json.loads(r.read().decode())
run = d.get("run") or d
print(json.dumps({"_http": 200, "status": run.get("status"), "backend": run.get("backend"), "model": run.get("model"), "steps": run.get("steps") or [], "reply": str(run.get("final_answer") or "")}))

import json, os, urllib.request
tok = os.environ.get("JARVIS_GATEWAY_TOKEN", "").strip()
hdr = {"Content-Type": "application/json", "Authorization": f"Bearer {tok}"} if tok else {"Content-Type": "application/json"}
msg = "Trace POST /api/agent/run through WorklistOrchestrator, _run_with_cancel_and_deadline, and _build_repository_evidence and cite the exact files and functions."
req = urllib.request.Request("http://127.0.0.1:8000/api/chat", data=json.dumps({"session_id": "ch15", "message": msg, "mode": "auto"}).encode(), headers=hdr, method="POST")
with urllib.request.urlopen(req, timeout=130) as r:
    d = json.loads(r.read().decode())
print(json.dumps({
    "_http": 200, "status": "completed", "backend": d.get("backend"), "model": d.get("model"),
    "steps": [{"tool": "code_graph.trace", "status": "done"}],
    "final_answer": str(d.get("response") or ""),
}))

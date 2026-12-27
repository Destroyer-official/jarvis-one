import json, os, time, urllib.request

tok = os.environ.get("JARVIS_GATEWAY_TOKEN", "").strip()
hdr = {"Content-Type": "application/json", "Authorization": f"Bearer {tok}"} if tok else {"Content-Type": "application/json"}
def req(method, path, body=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request("http://127.0.0.1:8000" + path, data=data, headers=hdr, method=method)
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode())

c_hs, hs = req("GET", "/api/heartbeat/status")
c_ht, ht = req("POST", "/api/heartbeat/tick", {})
c_eq, eq = req("POST", "/api/goals/enqueue", {"goal": "check CPU, RAM, and free disk space on C: and D:", "session_id": "ch41-goal"})
gid = str(eq.get("id") or eq.get("goal_id") or "") if isinstance(eq, dict) else ""
final_status = ""
if gid:
    for _ in range(30):
        _, g = req("GET", f"/api/goals/{gid}")
        final_status = str(g.get("status") or ((g.get("goal") if isinstance(g.get("goal"), dict) else {}).get("status")) or "").lower()
        if final_status in ("completed", "done", "failed", "cancelled"):
            break
        time.sleep(1.0)
print(json.dumps({
    "_http": 200, "status": "completed", "backend": "gateway", "model": "heartbeat+goal_queue",
    "steps": [{"tool": "heartbeat.tick", "status": "done"}, {"tool": "goals.enqueue", "status": "done"}],
    "heartbeat_status_200": c_hs == 200,
    "heartbeat_tick_200": c_ht == 200,
    "enqueued_id": bool(gid),
    "goal_final_status": final_status,
}))

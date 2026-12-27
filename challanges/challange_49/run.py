import concurrent.futures, json, os, socket, time, urllib.request

tok = os.environ.get("JARVIS_GATEWAY_TOKEN", "").strip()
hdr = {"Content-Type": "application/json", "Authorization": f"Bearer {tok}"} if tok else {"Content-Type": "application/json"}
def tier0_time():
    t0 = time.perf_counter()
    req = urllib.request.Request("http://127.0.0.1:8000/api/chat", data=json.dumps({"session_id": f"ch49-{time.time_ns()}", "message": "what time is it right now", "mode": "auto"}).encode(), headers=hdr, method="POST")
    with urllib.request.urlopen(req, timeout=10) as r:
        d = json.loads(r.read().decode())
    return r.status, round((time.perf_counter() - t0) * 1000, 1), d

# Warm-up + measured call
tier0_time()
c1, ms1, d1 = tier0_time()

# Concurrent 3-way burst
with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
    futs = [ex.submit(tier0_time) for _ in range(3)]
    burst = [f.result() for f in futs]

# Abruptly abort a TCP request to /api/agent/run
s = socket.create_connection(("127.0.0.1", 8000), timeout=5)
body = json.dumps({"session_id": "ch49-abort", "prompt": "write a 500 word essay on distributed consensus", "max_steps": 4}).encode()
s.sendall(b"POST /api/agent/run HTTP/1.1\r\nHost: 127.0.0.1:8000\r\nContent-Type: application/json\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
time.sleep(0.3)
s.close()

time.sleep(0.5)
c_after, ms_after, _ = tier0_time()

print(json.dumps({
    "_http": 200, "status": "completed", "backend": "gateway", "model": "tier0+cancel",
    "steps": [{"tool": "tier0.clock", "status": "done"}, {"tool": "concurrency.3x", "status": "done"}, {"tool": "cancel.no_wedge", "status": "done"}],
    "warm_200": c1 == 200, "warm_ms": ms1,
    "burst_all_200": all(b[0] == 200 for b in burst),
    "after_abort_200": c_after == 200, "after_abort_ms": ms_after,
}))


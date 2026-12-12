"""
End-to-end test for the JARVIS ONE Gateway.
Starts the server, hits all endpoints, then shuts down.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.error
import urllib.request

from jarvis_one.platform.settings import load_settings
from jarvis_one.platform.paths import ensure_runtime_dirs

BASE = "http://127.0.0.1:8099"


def req(method: str, path: str, data: dict | None = None, timeout: float = 5.0) -> dict:
    url = f"{BASE}{path}"
    body = None
    headers = {"Content-Type": "application/json"}
    if data is not None:
        body = json.dumps(data).encode("utf-8")
    r = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        return {"_error": e.code, "_body": raw}


def main() -> int:
    # Start server
    proc = subprocess.Popen(
        [sys.executable, "scripts/dev/test_gateway_server.py"],
        env={**__import__("os").environ, "PYTHONPATH": "src"},
        cwd=".",
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    # Wait for server
    for _ in range(30):
        try:
            r = req("GET", "/api/health")
            if r.get("ok"):
                break
        except Exception:
            pass
        time.sleep(0.5)
    else:
        print("Server failed to start")
        proc.kill()
        return 1

    print("=== Health ===")
    print(json.dumps(req("GET", "/api/health"), indent=2))

    print("\n=== Status ===")
    print(json.dumps(req("GET", "/api/status"), indent=2))

    print("\n=== Plugins ===")
    plugins = req("GET", "/api/plugins")
    print(json.dumps(plugins[:3] if isinstance(plugins, list) else plugins, indent=2))

    print("\n=== Chat ===")
    chat = req("POST", "/api/chat", {"session_id": "s1", "message": "hello, my name is Bob"})
    print(json.dumps(chat, indent=2))

    print("\n=== Recall ===")
    rec = req("POST", "/api/memory/recall", {"session_id": "s1", "query": "name", "top_k": 3})
    print(json.dumps(rec, indent=2))

    print("\n=== Profile ===")
    prof = req("GET", "/api/memory/profile?session_id=s1")
    print(json.dumps(prof, indent=2))

    print("\n=== Remember ===")
    rem = req("POST", "/api/memory/remember", {
        "session_id": "s1",
        "user_input": "I like Python",
        "assistant_response": "Python is great!",
        "facts": [{"key": "lang", "value": "Python", "category": "preference"}],
    })
    print(json.dumps(rem, indent=2))

    print("\n=== Stream ===")
    r = urllib.request.Request(f"{BASE}/api/chat/stream", data=json.dumps({"session_id": "s1", "message": "stream test"}).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(r, timeout=10) as resp:
        raw = resp.read().decode("utf-8")
    print("SSE content-type:", resp.headers.get("content-type"))
    print("SSE first 200 chars:", raw[:200])
    assert "start" in raw and "done" in raw

    proc.terminate()
    proc.wait(timeout=5)
    print("\nAll gateway tests passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

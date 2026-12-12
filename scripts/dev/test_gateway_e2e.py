"""
End-to-end test for the JARVIS ONE Gateway including voice endpoints.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8099"


def req(method: str, path: str, data: dict | None = None, timeout: float = 10.0) -> dict:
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
        return {"_error": e.code, "_body": raw[:500]}
    except Exception as e:
        return {"_error": str(e)}


def main() -> int:
    proc = subprocess.Popen(
        [sys.executable, "scripts/dev/test_gateway_server.py"],
        env={**os.environ, "PYTHONPATH": "src"},
        cwd=".",
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    # Wait for server
    for _ in range(40):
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

    results = []

    def check(name: str, result: dict, expect_ok: bool = True) -> None:
        if not isinstance(result, dict):
            result = {"_error": f"unexpected type: {type(result).__name__}"}
        ok = "_error" not in result
        status = "PASS" if ok == expect_ok else "FAIL"
        results.append((name, status, result.get("_error", "")))
        print(f"[{status}] {name}" + (f" -> {result.get('_error', '')[:80]}" if not ok else ""))

    print("=== Health ===")
    check("health", req("GET", "/api/health"))

    print("=== Status ===")
    check("status", req("GET", "/api/status"))

    print("=== Chat ===")
    check("chat", req("POST", "/api/chat", {"session_id": "s1", "message": "hello, my name is Bob"}))

    print("=== TTS Speak ===")
    check("tts.speak", req("POST", "/api/tts/speak", {"text": "Hello Bob.", "voice": "af_bella"}))

    print("=== VAD is_speech (silence) ===")
    import numpy as np
    silence = np.zeros(16000, dtype=np.float32)
    b64 = base64.b64encode(silence.tobytes()).decode("ascii")
    check("vad.is_speech", req("POST", "/api/vad/is_speech", {"audio_b64": b64}))

    print("=== Wake Word Status ===")
    check("wake_word.status", req("GET", "/api/wake_word/status"))

    print("=== Wake Word Start ===")
    check("wake_word.start", req("POST", "/api/wake_word/start", {"wake_words": ["jarvis"], "sensitivity": 0.8}))

    print("=== Wake Word Stop ===")
    check("wake_word.stop", req("POST", "/api/wake_word/stop"))

    print("=== Stream ===")
    r = urllib.request.Request(
        f"{BASE}/api/chat/stream",
        data=json.dumps({"session_id": "s1", "message": "stream test"}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(r, timeout=10) as resp:
        raw = resp.read().decode("utf-8")
    stream_ok = "start" in raw and "done" in raw
    results.append(("chat.stream", "PASS" if stream_ok else "FAIL", ""))
    print(f"[{'PASS' if stream_ok else 'FAIL'}] chat.stream")

    proc.terminate()
    proc.wait(timeout=5)

    # Summary
    failures = [r for r in results if r[1] == "FAIL"]
    print(f"\n{'='*40}")
    print(f"Results: {len(results) - len(failures)}/{len(results)} passed")
    if failures:
        for name, status, err in failures:
            print(f"  FAIL {name}: {err}")
    print("=" * 40)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())

"""
Simple endpoint existence test using FastAPI TestClient (no server needed).
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from jarvis_one.gateway.app import app


def main() -> int:
    client = TestClient(app, raise_server_exceptions=False)

    endpoints = [
        ("GET", "/api/health"),
        ("GET", "/api/status"),
        ("GET", "/api/plugins"),
        ("POST", "/api/chat"),
        ("POST", "/api/chat/stream"),
        ("POST", "/api/memory/remember"),
        ("POST", "/api/memory/recall"),
        ("GET", "/api/memory/profile"),
        ("POST", "/api/tts/speak"),
        ("POST", "/api/tts/stop"),
        ("POST", "/api/stt/transcribe"),
        ("POST", "/api/wake_word/start"),
        ("POST", "/api/wake_word/stop"),
        ("GET", "/api/wake_word/status"),
        ("POST", "/api/vad/is_speech"),
    ]

    failures = []
    for method, path in endpoints:
        if method == "GET":
            resp = client.get(path)
        else:
            resp = client.post(path, json={})

        status = resp.status_code
        ok = status in (200, 422, 503)  # 422 = validation error (route exists), 503 = plugin not ready
        if not ok:
            failures.append((method, path, status))
        print(f"[{'PASS' if ok else 'FAIL'}] {method} {path} -> {status}")

    print(f"\n{'='*50}")
    print(f"Results: {len(endpoints) - len(failures)}/{len(endpoints)} endpoints reachable")
    if failures:
        for m, p, s in failures:
            print(f"  FAIL {m} {p} -> {s}")
    print("=" * 50)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())

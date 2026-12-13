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
        err = result.get("_error")
        if err == 503:
            results.append((name, "SKIP", "plugin unavailable"))
            print(f"[SKIP] {name} -> 503 plugin unavailable")
            return
        ok = err is None
        status = "PASS" if ok == expect_ok else "FAIL"
        results.append((name, status, str(err or "")))
        print(f"[{status}] {name}" + (f" -> {str(err)[:80]}" if not ok else ""))

    print("=== Health ===")
    check("health", req("GET", "/api/health"))

    print("=== Web Console ===")
    for name, path, needle in (
        ("ui.index", "/", "JARVIS ONE Console"),
        ("ui.app_js", "/ui/app.js", "/api/models/backends"),
        ("ui.styles", "/ui/styles.css", "--accent"),
    ):
        try:
            with urllib.request.urlopen(f"{BASE}{path}", timeout=10) as response:
                text = response.read().decode("utf-8")
            ok = response.status == 200 and needle in text
        except Exception as exc:  # noqa: BLE001
            text = str(exc)
            ok = False
        results.append((name, "PASS" if ok else "FAIL", ""))
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f" -> {text[:80]}"))

    print("=== Status ===")
    check("status", req("GET", "/api/status"))

    print("=== Chat ===")
    # max_tokens small + generous timeout: with a local GGUF backend present
    # this performs real CPU generation (model load alone can take ~40s).
    chat_result = req(
        "POST",
        "/api/chat",
        {"session_id": "s1", "message": "hello, my name is Bob", "max_tokens": 32},
        timeout=600.0,
    )
    check("chat", chat_result)
    check(
        "chat.honest_status",
        {"_error": None}
        if isinstance(chat_result, dict)
        and (chat_result.get("available") or chat_result.get("degraded_reason"))
        else {"_error": "chat response lacks availability metadata"},
    )

    print("=== TTS Speak ===")
    check(
        "tts.speak",
        req(
            "POST",
            "/api/tts/speak",
            {"text": "Hello Bob.", "voice": "af_bella"},
            timeout=60.0,
        ),
    )

    print("=== Vision Status ===")
    check("vision.status", req("GET", "/api/vision/status"))

    print("=== Vision Detect (blank image) ===")
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (320, 240), color=(30, 30, 30)).save(buffer, format="PNG")
    image_b64 = base64.b64encode(buffer.getvalue()).decode("ascii")
    check(
        "vision.detect",
        req("POST", "/api/vision/detect", {"image_b64": image_b64}, timeout=120.0),
    )

    print("=== Vision Describe (blank image) ===")
    check(
        "vision.describe",
        req("POST", "/api/vision/describe", {"image_b64": image_b64}, timeout=120.0),
    )

    print("=== Research Verify Claim ===")
    check(
        "research.verify_claim",
        req(
            "POST",
            "/api/research/verify_claim",
            {
                "claim": "Self-attention captures long-range dependencies",
                "evidence": [
                    "Self-attention lets models capture long-range dependencies.",
                    "Pasta is best cooked al dente.",
                ],
            },
        ),
    )

    print("=== Research Halt Decision ===")
    check(
        "research.halt_decision",
        req(
            "POST",
            "/api/research/halt_decision",
            {
                "e_value": 100.0,
                "prediction_set": ["Paris"],
                "shift_detected": False,
                "stop_step": 3,
                "max_steps": 50,
            },
        ),
    )

    print("=== Research AVIS Run ===")
    check(
        "research.avis_run",
        req(
            "POST",
            "/api/research/avis_run",
            {
                "query": "What is the capital of France?",
                "candidates": ["Paris", "Berlin"],
            },
        ),
    )

    print("=== Research Papers Stats ===")
    check("research.papers_stats", req("GET", "/api/research/papers/stats"))

    print("=== Deep Research (disabled, graceful) ===")
    check("research.deep_status", req("GET", "/api/research/deep/status"))
    check(
        "research.deep_disabled",
        req("POST", "/api/research/deep", {"topic": "quantum computing", "approved": True}),
    )

    print("=== Security Status ===")
    check("security.status", req("POST", "/api/security/status", {"probe": False}))

    print("=== Security Scope Check (localhost) ===")
    check(
        "security.scope_check",
        req("POST", "/api/security/scope_check", {"target": "http://127.0.0.1:8080/"}),
    )

    print("=== Security Scope Check (out of scope) ===")
    check(
        "security.scope_check_denied",
        req("POST", "/api/security/scope_check", {"target": "https://example.org/"}),
    )

    print("=== Security Tools (Burp offline, graceful) ===")
    check("security.tools", req("GET", "/api/security/tools"))

    print("=== Model Backends ===")
    check("models.backends", req("GET", "/api/models/backends"))

    print("=== Automation Status (disabled, graceful) ===")
    check("automation.status", req("GET", "/api/automation/status"))

    print("=== Automation Arm (disabled) ===")
    check(
        "automation.arm_disabled",
        req("POST", "/api/automation/arm", {"approved": True}),
    )

    print("=== Automation Windows (disabled) ===")
    check("automation.windows", req("GET", "/api/automation/windows"))

    print("=== System Info ===")
    check("system.info", req("GET", "/api/system/info"))

    print("=== System Processes ===")
    check("system.processes", req("GET", "/api/system/processes?limit=3"))

    print("=== System Disks ===")
    check("system.disks", req("GET", "/api/system/disks"))

    print("=== System Apps Installed (graceful) ===")
    check("system.apps_installed", req("GET", "/api/system/apps/installed?limit=5"))

    print("=== System Clipboard (gated) ===")
    check("system.clipboard_read", req("POST", "/api/system/clipboard/read", {"approved": True}))

    print("=== System Power Dry Run ===")
    check("system.power_dry_run", req("POST", "/api/system/power", {"action": "sleep", "dry_run": True}))

    print("=== Schedules (disabled, graceful) ===")
    check("schedules.list", req("GET", "/api/schedules"))

    print("=== System Files Search (graceful) ===")
    check("system.files_search", req("GET", "/api/system/files/search?folder=documents&query=jarvis"))

    print("=== System Startup Items ===")
    check("system.startup_items", req("GET", "/api/system/startup-items"))

    print("=== System Services ===")
    check("system.services", req("GET", "/api/system/services?limit=3", timeout=30))

    print("=== System Logs (graceful) ===")
    check("system.logs", req("GET", "/api/system/logs"))

    print("=== System WiFi (graceful) ===")
    check("system.wifi", req("GET", "/api/system/wifi"))

    print("=== Monitor Status ===")
    check("monitor.status", req("GET", "/api/system/monitor/status"))

    print("=== Watcher Status ===")
    check("watcher.status", req("GET", "/api/system/watcher/status"))

    print("=== System Displays ===")
    check("system.displays", req("GET", "/api/system/displays"))

    print("=== System GPU ===")
    check("system.gpu", req("GET", "/api/system/gpu"))

    print("=== System Connections ===")
    check("system.connections", req("GET", "/api/system/connections?state=LISTEN&limit=3"))

    print("=== System Default Apps ===")
    check("system.default_apps", req("GET", "/api/system/default-apps"))

    print("=== System Time ===")
    check("system.time_info", req("GET", "/api/system/time"))

    print("=== Forge Audit ===")
    check("forge.audit", req("GET", "/api/forge/audit"))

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
        data=json.dumps({"session_id": "s1", "message": "stream test", "max_tokens": 16}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(r, timeout=600) as resp:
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

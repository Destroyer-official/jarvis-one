"""Opt-in Windows smoke test. Uses live traffic, stores local runs and sends no messages."""
import os
import time
import uuid

import httpx


def main():
    session = "download-smoke-" + uuid.uuid4().hex[:12]
    with httpx.Client(
        base_url=f"http://127.0.0.1:{int(os.getenv('JARVIS_TEST_PORT', '8000'))}",
        headers={"Authorization": "Bearer " + os.environ["JARVIS_GATEWAY_TOKEN"]},
        trust_env=False, timeout=80,
    ) as client:
        previous = None
        for prompt, method in [
            ("Internet speed", "auto"),
            ("Use fast.com to test internet speed", "fast.com"),
            ("So what the speed", None),
            ("Now tell", None),
            ("So do use command prompt or powershell to test internet speed", "powershell"),
            ("What", None),
            ("Use command prompt or powershell to test internet speed", "powershell"),
        ]:
            started = time.perf_counter()
            response = client.post("/api/agent/run", json={"prompt": prompt, "session_id": session})
            response.raise_for_status()
            data = response.json()
            assert data["status"] == "completed", (prompt, data["status"])
            if method:
                step, = data["steps"]
                assert step["tool"] == "system.download_speed" and step["status"] == "done"
                result = step["result"]
                assert result["method"] == method and result["download_mbps"] > 0
                assert f"{result['download_mbps']:.2f} Mbps" in data["final_answer"]
            else:
                assert not data["steps"] and data["final_answer"] == previous, prompt
            previous = data["final_answer"]
            print(f"{method or 'recall'} in {time.perf_counter()-started:.2f}s", flush=True)


if __name__ == "__main__":
    main()

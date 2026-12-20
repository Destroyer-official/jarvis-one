"""Exercise an explicitly configured loopback gateway with read-only Windows commands."""
import asyncio
import os
import statistics
import sys
import time

import httpx


async def main():
    if os.name != "nt":
        raise RuntimeError("This test requires Windows")
    token = os.environ["JARVIS_GATEWAY_TOKEN"]
    if len(token) < 32:
        raise RuntimeError("Configure gateway authentication before testing")
    durations = {"cmd": [], "powershell": [], "health": []}
    limit = asyncio.Semaphore(8)
    async with httpx.AsyncClient(
        base_url=f"http://127.0.0.1:{int(os.environ.get('JARVIS_TEST_PORT', '8000'))}", timeout=25, trust_env=False,
        headers={"Authorization": "Bearer " + token},
    ) as client:
        async def run(argv, timeout=15):
            response = await client.post("/api/system/shell", json={
                "argv": argv, "approved": True, "timeout": timeout,
            })
            response.raise_for_status()
            return response.json()

        async def probe(i):
            async with limit:
                started = time.perf_counter()
                if i % 4 == 0:
                    kind = "health"
                    response = await client.get("/api/health")
                    response.raise_for_status()
                    assert response.json()["ok"]
                else:
                    kind = "cmd" if i % 4 != 1 else "powershell"
                    argv = (["cmd.exe", "/d", "/c", "echo", str(i * i)] if kind == "cmd" else
                            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", f"{i} * {i}"])
                    result = await run(argv)
                    assert result.get("ok") and result["stdout"].strip() == str(i * i), (kind, i)
                durations[kind].append((time.perf_counter() - started) * 1000)

        slow = asyncio.create_task(run([sys.executable, "-c", "import time; time.sleep(30)"], timeout=1))
        await asyncio.gather(*(probe(i) for i in range(48)))
        assert (await slow).get("timed_out")
        failed = await run(["cmd.exe", "/d", "/c", "exit", "/b", "7"])
        assert not failed["ok"] and failed["returncode"] == 7
        await probe(51)
        for name, timings in durations.items():
            print(name, len(timings), "median_ms", round(statistics.median(timings)), "max_ms", round(max(timings)))


if __name__ == "__main__":
    asyncio.run(main())

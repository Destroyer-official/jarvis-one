"""
Real container acceptance test (explicit opt-in).

Builds the core image with a real Docker engine, starts the container, and
checks the gateway over the published port: /api/health answers and the
console HTML is served. The container is removed afterwards.

The Docker engine can live natively or inside WSL (this machine only has the
latter); the script detects which and reports what it used.

    $env:JARVIS_ACCEPT_CONTAINERS='1'
    artifacts\\venv\\Scripts\\python.exe scripts\\acceptance\\test_containers_real.py

Partial build progress is cached by BuildKit, so an interrupted run resumes.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OPT_IN = "JARVIS_ACCEPT_CONTAINERS"
HEALTH_URL = "http://127.0.0.1:8000/api/health"
CONSOLE_URL = "http://127.0.0.1:8000/"
FAILURES: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


def docker_prefix() -> list[str] | None:
    """Return the command prefix that runs the docker CLI, or None."""
    if shutil.which("docker"):
        return ["docker"]
    if shutil.which("wsl"):
        probe = subprocess.run(["wsl", "docker", "--version"], capture_output=True, text=True, timeout=60)
        if probe.returncode == 0:
            # -E preserves the forwarded JARVIS_GATEWAY_TOKEN for compose interpolation.
            return ["wsl", "sudo", "-n", "-E", "docker"]
    return None


def compose(prefix: list[str], *args: str, timeout: int = 3600) -> subprocess.CompletedProcess:
    env = {**os.environ}
    # Containers bind 0.0.0.0, which the gateway refuses without a token
    # (fail-closed bind guard); supply a test token for the acceptance run.
    env.setdefault("JARVIS_GATEWAY_TOKEN", "container-acceptance-token-1234567890")
    if prefix and prefix[0] == "wsl":
        # Forward the token into the WSL shell environment for compose interpolation.
        existing = env.get("WSLENV", "")
        parts = [p for p in existing.split(":") if p]
        if "JARVIS_GATEWAY_TOKEN" not in parts:
            parts.append("JARVIS_GATEWAY_TOKEN")
        env["WSLENV"] = ":".join(parts)
    return subprocess.run(
        [*prefix, "compose", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
    )


def http_get(url: str, timeout: float = 5.0) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:  # type: ignore[attr-defined]
        return exc.code, ""
    except Exception:  # noqa: BLE001 - connection refused while starting
        return 0, ""


def main() -> int:
    if os.environ.get(OPT_IN) != "1":
        print(f"SKIP: set {OPT_IN}=1 to build and run the container for real")
        return 0

    prefix = docker_prefix()
    if prefix is None:
        print("SKIP: no Docker engine on PATH or in WSL")
        return 0
    print(f"       using: {' '.join(prefix)}")

    try:
        build = compose(prefix, "--profile", "core", "build", "core")
        tail = (build.stdout + build.stderr).strip().splitlines()[-6:]
        check("container.build_core", build.returncode == 0, " | ".join(tail)[-400:])
        if build.returncode != 0:
            return 1

        up = compose(prefix, "--profile", "core", "up", "-d", "core", timeout=300)
        check("container.start_core", up.returncode == 0, (up.stderr or up.stdout)[-300:])
        if up.returncode != 0:
            return 1

        health = None
        console = ""
        deadline = time.time() + 150
        while time.time() < deadline:
            status, body = http_get(HEALTH_URL)
            if status == 200:
                health = body
                break
            time.sleep(3)
        check("container.health", health is not None, "no 200 from /api/health within 150s")
        if health:
            print(f"       health: {health[:160]}")

        status, console = http_get(CONSOLE_URL)
        check("container.console", status == 200 and "JARVIS ONE Console" in console, f"status={status}")
    finally:
        if prefix is not None:
            down = compose(prefix, "--profile", "core", "down", "--remove-orphans", timeout=300)
            if down.returncode != 0:
                print(f"WARN: compose down failed: {(down.stderr or down.stdout)[-200:]}")

    if FAILURES:
        print(f"\nFAIL: {len(FAILURES)} check(s) failed: {', '.join(FAILURES)}")
        return 1
    print("\nPASS: real container acceptance complete")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""
Static validation for the container assets.

This machine has no Docker Desktop, so images cannot be built from the Windows
side. This script validates everything that can be checked without an engine:
Dockerfile structure, Compose profiles/ports/volumes, and Linux-installable
requirement files, and it uses the Docker engine inside WSL when present to
run a real `docker compose config`. It deliberately does not claim the images
run.

Run:
    artifacts\\venv\\Scripts\\python.exe scripts\\dev\\validate_containers.py
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from typing import Iterable

import yaml

ROOT = Path(__file__).resolve().parents[2]

EXPECTED_SERVICES = {"core", "voice", "vision", "research", "security"}
EXPECTED_PORTS = {
    "core": "8000:8000",
    "voice": "8001:8000",
    "vision": "8002:8000",
    "research": "8003:8000",
    "security": "8004:8000",
}
WINDOWS_ONLY = ("pywin32", "pywinauto", "comtypes")


def parse_dockerfile(text: str) -> list[str]:
    """Join continuation lines into one instruction per entry."""
    instructions: list[str] = []
    buffer = ""
    for raw in text.splitlines():
        line = raw.rstrip()
        if not buffer and (not line.strip() or line.lstrip().startswith("#")):
            continue
        if line.lstrip().startswith("#"):
            continue
        if line.endswith("\\"):
            buffer += line[:-1].strip() + " "
        else:
            buffer += line
            instructions.append(buffer.strip())
            buffer = ""
    if buffer.strip():
        instructions.append(buffer.strip())
    return instructions


def validate_dockerfile(path: Path = ROOT / "docker" / "Dockerfile") -> list[str]:
    errors: list[str] = []
    if not path.exists():
        return [f"missing {path}"]

    instructions = parse_dockerfile(path.read_text(encoding="utf-8"))
    joined = "\n".join(instructions)

    if not instructions or not instructions[0].upper().startswith("FROM PYTHON:3.15-SLIM"):
        errors.append("Dockerfile must start FROM python:3.15-slim")
    if not any(line.upper().startswith("USER JARVIS") for line in instructions):
        errors.append("Dockerfile must drop privileges with USER jarvis")
    if not any(line.upper().startswith("HEALTHCHECK") for line in instructions):
        errors.append("Dockerfile must define HEALTHCHECK")
    if not any("jarvis" in line and "up" in line for line in instructions if line.upper().startswith("CMD")):
        errors.append('Dockerfile CMD must run "jarvis up"')

    for required in (
        "COPY requirements ./requirements",
        "COPY pyproject.toml README.md ./",
        "COPY src ./src",
        "COPY configs ./configs",
    ):
        if required not in joined:
            errors.append(f"Dockerfile missing: {required}")

    if "COPY . ." in joined:
        errors.append("Dockerfile must not copy the whole build context")
    if any(line.upper().startswith("COPY MODELS") for line in instructions):
        errors.append("Dockerfile must not bake model weights into the image")

    core = ROOT / "requirements" / "core.txt"
    if not core.exists():
        errors.append("requirements/core.txt is missing")
    else:
        for line in core.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped.startswith("#") or not stripped:
                continue
            name = stripped.split(";")[0].split("==")[0].split(">=")[0].strip().lower()
            if name in WINDOWS_ONLY and "sys_platform" not in stripped:
                errors.append(f"{name} needs a sys_platform marker for Linux containers")

    for line in instructions:
        upper = line.upper()
        if upper.startswith(("ADD ",)):
            errors.append(f"prefer COPY over ADD: {line}")

    return errors


def validate_compose(path: Path = ROOT / "docker-compose.yml") -> list[str]:
    errors: list[str] = []
    if not path.exists():
        return [f"missing {path}"]

    payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if payload.get("name") != "jarvis-one":
        errors.append("compose project name must be jarvis-one")

    services = payload.get("services") or {}
    missing = EXPECTED_SERVICES - set(services)
    if missing:
        errors.append(f"compose missing services: {', '.join(sorted(missing))}")

    for name in sorted(EXPECTED_SERVICES & set(services)):
        service = services[name] or {}
        if name not in (service.get("profiles") or []):
            errors.append(f"{name}: missing profile {name!r}")
        build = service.get("build") or {}
        if build.get("dockerfile") != "docker/Dockerfile":
            errors.append(f"{name}: build.dockerfile must be docker/Dockerfile")
        if service.get("image") != f"jarvis-one:{name}":
            errors.append(f"{name}: image must be jarvis-one:{name}")
        ports = service.get("ports") or []
        if EXPECTED_PORTS.get(name) not in ports:
            errors.append(f"{name}: expected port {EXPECTED_PORTS.get(name)}, got {ports}")
        volumes = service.get("volumes") or []
        if "./configs:/app/configs:ro" not in volumes:
            errors.append(f"{name}: configs must be mounted read-only")
        if service.get("privileged"):
            errors.append(f"{name}: privileged mode is not allowed")

    security = services.get("security") or {}
    if "host.docker.internal:host-gateway" not in (security.get("extra_hosts") or []):
        errors.append("security: missing host.docker.internal mapping")

    seen: dict[str, str] = {}
    for name, service in services.items():
        for port in (service or {}).get("ports") or []:
            if port in seen:
                errors.append(f"port {port} published by both {seen[port]} and {name}")
            seen[port] = name

    return errors


def _print_checks(label: str, errors: Iterable[str]) -> int:
    errors = list(errors)
    if not errors:
        print(f"PASS: {label}")
        return 0
    print(f"FAIL: {label}")
    for error in errors:
        print(f"  - {error}")
    return 1


def _compose_config_command() -> list[str] | None:
    """Return a command that runs `docker compose config`, or None.

    Prefers a native docker CLI; falls back to the engine inside WSL because
    this development machine only has Docker installed there.
    """
    if shutil.which("docker"):
        return ["docker", "compose", "config", "--quiet"]
    if shutil.which("wsl"):
        probe = subprocess.run(
            ["wsl", "docker", "--version"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if probe.returncode == 0:
            # passwordless sudo in WSL; -n never blocks on a prompt
            return ["wsl", "sudo", "-n", "docker", "compose", "config", "--quiet"]
    return None


def main() -> int:
    failures = 0
    failures += _print_checks("Dockerfile", validate_dockerfile())
    failures += _print_checks("docker-compose.yml", validate_compose())

    command = _compose_config_command()
    if command:
        try:
            result = subprocess.run(
                command,
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=120,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            print(f"SKIP: docker compose config could not run ({exc})")
        else:
            failures += _print_checks(
                "docker compose config (WSL)" if command[0] == "wsl" else "docker compose config",
                [] if result.returncode == 0 else [result.stderr.strip() or "compose config failed"],
            )
    else:
        print("SKIP: docker CLI not installed (checked PATH and WSL)")

    print("Static container validation complete.")
    print("NOTE: this does not prove the images build or start; the Docker")
    print("acceptance test builds and runs the core profile for real.")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Static checks for the Docker/Compose assets (no Docker engine required)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _load_validator():
    path = ROOT / "scripts" / "dev" / "validate_containers.py"
    spec = importlib.util.spec_from_file_location("validate_containers", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


validator = _load_validator()


def test_dockerfile_is_structurally_valid():
    assert validator.validate_dockerfile() == []


def test_compose_is_structurally_valid():
    assert validator.validate_compose() == []


def test_cpu_torch_is_preinstalled():
    """The core set pulls torch transitively; the image must not drag in CUDA."""
    text = (ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8")
    torch_line = next(
        (line.strip() for line in text.splitlines() if '"$TORCH_CPU_INDEX" torch' in line),
        "",
    )
    assert torch_line, "Dockerfile must preinstall CPU torch"
    # the CPU install must come before the core requirements install in the RUN
    run_block = text[text.index("RUN --mount"):] if "RUN --mount" in text else text
    assert run_block.index("$TORCH_CPU_INDEX") < run_block.index("requirements/core.txt")


def test_continuation_lines_are_joined(tmp_path):
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_text(
        "# syntax=docker/dockerfile:1\n"
        "FROM python:3.15-slim\n"
        "RUN apt-get update \\\n"
        "    && apt-get install -y curl\n"
        "CMD [\"jarvis\", \"up\"]\n",
        encoding="utf-8",
    )
    instructions = validator.parse_dockerfile(dockerfile.read_text(encoding="utf-8"))
    assert instructions[0] == "FROM python:3.15-slim"
    assert instructions[1].startswith("RUN apt-get update")
    assert "curl" in instructions[1]

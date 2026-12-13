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


def test_continuation_lines_are_joined(tmp_path):
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_text(
        "# syntax=docker/dockerfile:1\n"
        "FROM python:3.12-slim\n"
        "RUN apt-get update \\\n"
        "    && apt-get install -y curl\n"
        "CMD [\"jarvis\", \"up\"]\n",
        encoding="utf-8",
    )
    instructions = validator.parse_dockerfile(dockerfile.read_text(encoding="utf-8"))
    assert instructions[0] == "FROM python:3.12-slim"
    assert instructions[1].startswith("RUN apt-get update")
    assert "curl" in instructions[1]

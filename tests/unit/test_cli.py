"""Unit tests for the unified `jarvis` CLI (no long-running processes)."""

from __future__ import annotations

import argparse

from jarvis_one import __version__
from jarvis_one.cli import doctor, main


def test_version_is_release():
    assert __version__ == "1.0.0"


def test_parser_exposes_release_commands():
    parser = main.build_parser()
    actions = {
        action.dest: action
        for action in parser._actions
        if isinstance(action, argparse._SubParsersAction)
    }
    assert actions
    subparsers = next(iter(actions.values()))
    assert {
        "doctor",
        "up",
        "chat",
        "status",
        "smoke",
        "backup",
        "restore",
    }.issubset(subparsers.choices)


def test_parser_requires_no_command_and_prints_help(capsys):
    assert main.main([]) == 0
    assert "JARVIS ONE" in capsys.readouterr().out


def test_doctor_summary_separates_required_and_optional():
    checks = [
        ("python", True, "ok", False),
        ("fastapi", False, "missing", False),
        ("kokoro", False, "missing", True),
    ]
    result = doctor.summary(checks)
    assert result["ok"] is False
    assert result["required_failures"] == ["fastapi"]
    assert result["optional_failures"] == ["kokoro"]
    assert result["checks"] == 3


def test_doctor_json_output_is_machine_readable(capsys):
    code = doctor.main(["--json"])
    payload = capsys.readouterr().out
    assert payload.strip().startswith("[")
    assert code in (0, 1)

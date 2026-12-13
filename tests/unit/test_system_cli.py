"""CLI tests for `jarvis system` and `jarvis service` (dry-run only)."""

from __future__ import annotations

import json

from jarvis_one.cli import main


def test_parser_exposes_system_and_service():
    import argparse

    parser = main.build_parser()
    actions = {
        action.dest: action
        for action in parser._actions
        if isinstance(action, argparse._SubParsersAction)
    }
    subparsers = next(iter(actions.values()))
    assert {"system", "service"}.issubset(subparsers.choices)


def test_system_info_json(capsys):
    assert main.main(["system", "info", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["available"] is True
    assert payload["os"]


def test_system_processes_json(capsys):
    assert main.main(["system", "processes", "--limit", "3", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert "processes" in payload
    assert len(payload["processes"]) <= 3


def test_service_status(capsys):
    assert main.main(["service", "status"]) == 0
    out = capsys.readouterr().out
    assert "mechanism" in out


def test_service_install_is_dry_run_by_default(capsys):
    assert main.main(["service", "install"]) == 0
    out = capsys.readouterr().out
    assert "dry run" in out
    assert "--execute" in out


def test_service_uninstall_is_dry_run_by_default(capsys):
    assert main.main(["service", "uninstall"]) == 0
    out = capsys.readouterr().out
    assert "dry run" in out

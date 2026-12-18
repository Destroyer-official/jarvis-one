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


def test_check_port_accepts_running_jarvis_gateway(monkeypatch):
    import io
    import json as _json

    monkeypatch.setattr(doctor.socket, "socket", _BusySocket)

    class _Resp:
        status = 200

        def read(self):
            return _json.dumps({"ok": True}).encode()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(doctor.urllib.request, "urlopen", lambda url, timeout=None: _Resp())
    label, ok, message = doctor._check_port("127.0.0.1", 8000)
    assert ok is True
    assert "running JARVIS gateway" in message


def test_check_port_rejects_foreign_occupant(monkeypatch):
    monkeypatch.setattr(doctor.socket, "socket", _BusySocket)

    def _boom(url, timeout=None):
        raise OSError("refused")

    monkeypatch.setattr(doctor.urllib.request, "urlopen", _boom)
    label, ok, message = doctor._check_port("127.0.0.1", 8000)
    assert ok is False
    assert message.endswith("in use")


class _BusySocket:
    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def settimeout(self, _t):
        pass

    def connect_ex(self, _addr):
        return 0  # port busy


def test_doctor_reports_gguf_gpu_offload_check():
    checks = doctor.run_checks()
    labels = [c[0] for c in checks]
    assert "GGUF GPU offload" in labels

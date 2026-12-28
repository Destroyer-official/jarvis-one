"""Unit tests for platform/system_ops.py (no host mutation)."""

from __future__ import annotations

import hashlib
import plistlib
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from jarvis_one.platform import system_ops


class _FakeProc:
    def __init__(self, info):
        self.info = info

    def as_dict(self, attrs=None):
        return dict(self.info)

    def create_time(self):
        return 1_700_000_000.0

    def memory_info(self):
        return SimpleNamespace(rss=1234, vms=5678)

    def cpu_percent(self, interval=0.0):
        return 3.5


def _fake_psutil(infos):
    procs = [_FakeProc(i) for i in infos]
    return SimpleNamespace(
        process_iter=lambda attrs=None: iter(procs),
        Process=lambda pid: _FakeProc(
            {"pid": pid, "name": "fake.exe", "exe": "/bin/fake", "cmdline": ["fake", "--x"],
             "status": "running", "username": "tester", "ppid": 1, "num_threads": 2}
        ),
    )


def test_system_info_shape():
    info = system_ops.get_system_info()
    assert info["available"] is True
    assert info["os"]
    assert info["python"]
    assert "logical" in info["cpu"]
    assert "path" in info["disk"]


def test_list_processes_filters_sorts_and_limits():
    fake = _fake_psutil(
        [
            {"pid": 1, "name": "alpha.exe", "username": "u", "memory_percent": 1.0, "cpu_percent": 9.0, "status": "running"},
            {"pid": 2, "name": "beta.exe", "username": "u", "memory_percent": 7.0, "cpu_percent": 1.0, "status": "running"},
            {"pid": 3, "name": "ALPHABET.exe", "username": "u", "memory_percent": 3.0, "cpu_percent": 2.0, "status": "sleeping"},
        ]
    )
    result = system_ops.list_processes(limit=1, psutil_module=fake)
    assert result["available"] is True
    assert result["total_seen"] == 3
    assert len(result["processes"]) == 1
    assert result["processes"][0]["name"] == "beta.exe"  # sorted by memory desc

    filtered = system_ops.list_processes(name="alpha", psutil_module=fake)
    assert {p["name"] for p in filtered["processes"]} == {"alpha.exe", "ALPHABET.exe"}


def test_process_detail_with_fake_psutil():
    fake = _fake_psutil([])
    detail = system_ops.process_detail(42, psutil_module=fake)
    assert detail["available"] is True
    assert detail["name"] == "fake.exe"
    assert detail["cmdline"] == "fake --x"
    assert detail["memory"] == {"rss": 1234, "vms": 5678}


class _Terminatable:
    def __init__(self, pid):
        self._pid = pid
        self._running = True
        self.killed = False

    def name(self):
        return "victim.exe"

    def terminate(self):
        self._running = False

    def is_running(self):
        return self._running

    def kill(self):
        self.killed = True
        self._running = False


def test_terminate_process_with_factory():
    result = system_ops.terminate_process(999, process_factory=_Terminatable, sleeper=lambda _: None)
    assert result["terminated"] is True
    assert result["name"] == "victim.exe"


def test_network_info_with_fake_psutil():
    addr = SimpleNamespace(family=2, address="192.168.1.5")
    fake = SimpleNamespace(net_if_addrs=lambda: {"eth0": [addr]})
    info = system_ops.network_info(psutil_module=fake)
    assert info["available"] is True
    assert info["interfaces"]["eth0"][0]["address"] == "192.168.1.5"
    assert "no external probe" in info["note"]


def test_parse_uninstall_entries_dedups_and_sorts():
    apps = system_ops._parse_uninstall_entries(
        [
            {"DisplayName": "Zeta", "Publisher": "Z Co"},
            {"DisplayName": "alpha"},
            {"DisplayName": "Zeta"},
            {"DisplayName": ""},
        ],
        limit=10,
    )
    assert [a["name"] for a in apps] == ["alpha", "Zeta"]


def test_macos_installed_apps(tmp_path):
    (tmp_path / "Cool.app").mkdir()
    (tmp_path / "Notes.txt").write_text("x")
    apps = system_ops._macos_installed_apps(10, tmp_path)
    assert [a["name"] for a in apps] == ["Cool.app"]


def test_linux_installed_apps_parses_desktop_files(tmp_path):
    (tmp_path / "app.desktop").write_text(
        "[Desktop Entry]\nName=Cool App\nExec=cool --flag %U\nIcon=cool\n", encoding="utf-8"
    )
    apps = system_ops._linux_installed_apps(10, [tmp_path])
    assert apps[0]["name"] == "Cool App"
    assert apps[0]["exec"].startswith("cool")


def test_list_user_files_bounded_and_confined(tmp_path):
    docs = tmp_path / "Documents"
    docs.mkdir()
    (docs / "report.txt").write_text("hello")
    (docs / "photo.png").write_bytes(b"x")
    (docs / "sub").mkdir()

    result = system_ops.list_user_files(folder="documents", home=tmp_path)
    assert result["available"] is True
    names = {f["name"] for f in result["files"]}
    assert names == {"report.txt", "photo.png", "sub"}

    filtered = system_ops.list_user_files(folder="documents", query="report", home=tmp_path)
    assert [f["name"] for f in filtered["files"]] == ["report.txt"]

    escape = system_ops.list_user_files(folder="../../etc", home=tmp_path)
    assert escape["available"] is False


def test_clipboard_roundtrip_linux_fake(monkeypatch):
    monkeypatch.setattr(system_ops.shutil, "which", lambda name: "/usr/bin/xclip" if name == "xclip" else None)
    calls = {}

    def fake_runner(argv, **kwargs):
        calls["argv"] = argv
        calls["input"] = kwargs.get("input")
        return SimpleNamespace(returncode=0, stdout="pasted text", stderr="")

    write = system_ops.clipboard_write("copied!", system_name="Linux", runner=fake_runner, env={})
    assert write["available"] is True
    assert calls["input"] == "copied!"
    assert calls["argv"][0] == "xclip"

    read = system_ops.clipboard_read(system_name="Linux", runner=fake_runner, env={})
    assert read["text"] == "pasted text"


def test_notify_windows_avoids_live_nodelist_bug():
    captured = {}

    def fake_runner(argv, **kwargs):
        captured["argv"] = argv
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    result = system_ops.notify(
        "JARVIS ONE system alert",
        "memory_percent is at 96% (threshold 95%)",
        system_name="Windows",
        runner=fake_runner,
    )
    assert result["available"] is True
    script = captured["argv"][-1]
    assert "$ErrorActionPreference = 'Stop'" in script
    assert "GetElementsByTagName('text')" not in script
    assert "SelectSingleNode(\"//text[@id='1']\")" in script
    assert "SelectSingleNode(\"//text[@id='2']\")" in script
    assert "memory_percent is at 96% (threshold 95%)" in script


def test_notify_darwin_escapes_quotes():
    captured = {}

    def fake_runner(argv, **kwargs):
        captured["argv"] = argv
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    result = system_ops.notify('Say "hi"', "it's fine", system_name="Darwin", runner=fake_runner)
    assert result["available"] is True
    script = captured["argv"][-1]
    assert 'Say \\"hi\\"' in script


def test_notify_unavailable_without_tool(monkeypatch):
    monkeypatch.setattr(system_ops.shutil, "which", lambda name: None)
    result = system_ops.notify("t", "m", system_name="Linux", runner=lambda argv, **kw: None)
    assert result["available"] is False


def test_power_plan_and_execute_fake():
    plan = system_ops.power_plan("sleep", system_name="Linux")
    assert plan["argv"] == ["systemctl", "suspend"]
    with pytest.raises(ValueError):
        system_ops.power_plan("explode")

    def fake_runner(argv, **kwargs):
        assert argv == ["systemctl", "suspend"]
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    result = system_ops.execute_power("sleep", system_name="Linux", runner=fake_runner)
    assert result["ok"] is True


def test_open_target_windows_drive_letter(tmp_path):
    target = tmp_path / "invoice.py"
    target.write_text("print('ok')", encoding="utf-8")
    opened: list[str] = []
    result = system_ops.open_target(str(target), system_name="Windows", opener=opened.append)
    assert result["available"] is True
    assert result["kind"] == "path"
    assert opened == [str(target)]


def test_open_target_missing_windows_drive_path_is_not_parsed_as_a_scheme():
    result = system_ops.open_target(
        r"Z:\jarvis-test-missing\invoice.py",
        system_name="Windows",
        opener=lambda _target: None,
    )
    assert result["available"] is False
    assert "path does not exist" in result["reason"]
    assert "unsupported scheme" not in result["reason"]


def test_open_target_expands_windows_environment_paths(tmp_path, monkeypatch):
    target = tmp_path / "invoice.py"
    target.write_text("print('ok')", encoding="utf-8")
    monkeypatch.setenv("JARVIS_TEST_DIR", str(tmp_path))
    opened: list[str] = []

    result = system_ops.open_target(
        "$env:JARVIS_TEST_DIR\\invoice.py",
        system_name="Windows",
        opener=opened.append,
    )

    assert result["available"] is True
    assert result["kind"] == "path"
    assert opened == [str(target)]


def test_open_target_validation():
    missing = system_ops.open_target("definitely/not/here.txt")
    assert missing["available"] is False
    bad_scheme = system_ops.open_target("ftp://example.com/x")
    assert bad_scheme["available"] is False
    opened: list[str] = []
    ok = system_ops.open_target(
        "https://example.com/path",
        system_name="Linux",
        opener=opened.append,
    )
    assert ok["available"] is True
    assert ok["host"] == "example.com"
    assert opened == ["https://example.com/path"]


def test_undo_run_edits_verifies_restored_bytes(tmp_path):
    target = tmp_path / "important.txt"
    original = b"\x00original\r\n\xff"
    target.write_bytes(original)
    undo_dir = tmp_path / "undo"

    snapshot = system_ops.snapshot_for_undo(
        str(target),
        run_id="c10-proof",
        undo_dir=undo_dir,
        home=tmp_path,
    )
    assert snapshot["snapshotted"] is True
    target.write_bytes(b"modified")

    result = system_ops.undo_run_edits(
        "c10-proof",
        undo_dir=undo_dir,
        home=tmp_path,
    )

    assert result["ok"] is True
    assert target.read_bytes() == original
    assert result["restored"][0]["sha256"] == hashlib.sha256(original).hexdigest()


def test_render_systemd_unit():
    unit = system_ops.render_systemd_user_unit(["/usr/bin/python", "-m", "jarvis_one.cli.main", "up"])
    assert "ExecStart=/usr/bin/python -m jarvis_one.cli.main up" in unit
    assert "Restart=on-failure" in unit
    assert "[Install]" in unit


def test_render_launchd_plist_roundtrip():
    text = system_ops.render_launchd_plist(["/usr/bin/python", "-m", "jarvis_one.cli.main", "up"], keep_alive=True)
    data = plistlib.loads(text.encode("utf-8"))
    assert data["Label"] == system_ops.AUTOSTART_LABEL
    assert data["KeepAlive"] is True
    assert data["ProgramArguments"][1] == "-m"
    assert "logs" in data["StandardOutPath"]


def test_windows_schtasks_argv():
    create = system_ops.windows_schtasks_argv(
        ["C:\\py\\python.exe", "-m", "jarvis_one.cli.main", "up"],
        "create",
        launcher_path=Path("C:/bots/jarvis-one-gateway.cmd"),
    )
    assert create[:2] == ["schtasks", "/create"]
    assert "ONLOGON" in create
    assert system_ops.TASK_NAME in create
    assert any("jarvis-one-gateway.cmd" in part for part in create)
    delete = system_ops.windows_schtasks_argv([], "delete")
    assert delete == ["schtasks", "/delete", "/tn", system_ops.TASK_NAME, "/f"]


def test_render_windows_launcher():
    text = system_ops.render_windows_launcher(["C:\\py\\python.exe", "-m", "jarvis_one.cli.main", "up"])
    assert "@echo off" in text
    assert "cd /d" in text
    assert '"C:\\py\\python.exe" -m jarvis_one.cli.main up' in text


def test_service_apply_windows_fallback_to_autostart(tmp_path, monkeypatch):
    plan = system_ops.service_plan("install", system_name="Windows", home=tmp_path)
    launcher = tmp_path / "jarvis-one-gateway.cmd"
    plan["files"] = [{"path": str(launcher), "content": "launcher-body"}]

    def failing_runner(argv, **kwargs):
        return SimpleNamespace(returncode=1, stdout="", stderr="ERROR: Access is denied.")

    monkeypatch.setattr(
        system_ops, "autostart_set",
        lambda command=None: {"available": True, "installed": True, "path": "HKCU"},
    )
    applied = system_ops.service_apply(plan, runner=failing_runner)
    assert applied["ok"] is True
    assert launcher.exists()
    assert any(entry.get("fallback") == "autostart" for entry in applied["results"])


def test_gateway_command_uses_current_interpreter():
    argv = system_ops.gateway_command()
    assert argv[0] == sys.executable
    assert argv[1:] == ["-m", "jarvis_one.cli.main", "up"]


def test_autostart_linux_roundtrip(tmp_path):
    result = system_ops.autostart_set(system_name="Linux", home=tmp_path)
    assert result["installed"] is True
    status = system_ops.autostart_get(system_name="Linux", home=tmp_path)
    assert status["installed"] is True
    assert "jarvis_one.cli.main" in (status["command"] or "")
    removed = system_ops.autostart_remove(system_name="Linux", home=tmp_path)
    assert removed["removed"] is True
    assert system_ops.autostart_get(system_name="Linux", home=tmp_path)["installed"] is False


def test_autostart_darwin_writes_plist(tmp_path):
    system_ops.autostart_set(system_name="Darwin", home=tmp_path)
    plist_path = tmp_path / "Library/LaunchAgents" / f"{system_ops.AUTOSTART_LABEL}.plist"
    assert plist_path.exists()
    status = system_ops.autostart_get(system_name="Darwin", home=tmp_path)
    assert status["installed"] is True
    assert "jarvis_one.cli.main" in (status["command"] or "")


def test_service_plan_and_apply_linux(tmp_path):
    plan = system_ops.service_plan("install", system_name="Linux", home=tmp_path)
    assert plan["available"] is True
    assert plan["files"][0]["path"].endswith(".service")
    assert plan["commands"][0][0] == "systemctl"

    calls: list[list[str]] = []

    def fake_runner(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    applied = system_ops.service_apply(plan, runner=fake_runner)
    assert applied["ok"] is True
    unit = Path(plan["files"][0]["path"])
    assert unit.exists()
    assert calls and calls[0][0] == "systemctl"

    status = system_ops.service_status(system_name="Linux", home=tmp_path)
    assert status["installed"] is True

    uninstall = system_ops.service_plan("uninstall", system_name="Linux", home=tmp_path)
    applied2 = system_ops.service_apply(uninstall, runner=fake_runner)
    assert applied2["ok"] is True
    assert not unit.exists()


def test_subprocess_run_has_no_shell_in_notify_path():
    # notify must invoke a fixed argv list; assert by capturing with a fake runner.
    seen: dict = {}

    def fake_runner(argv, **kwargs):
        seen["argv"] = argv
        seen["shell"] = kwargs.get("shell")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    system_ops.notify("Title", "Body", system_name="Darwin", runner=fake_runner)
    assert isinstance(seen["argv"], list)
    assert seen["shell"] is None  # subprocess.run default: no shell
    assert subprocess.run is not None

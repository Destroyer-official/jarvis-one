"""Unit tests for the follow-up system_ops surface (fakes + tmp dirs only)."""

from __future__ import annotations

import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from jarvis_one.platform import system_ops


class FakeWinreg:
    HKEY_CURRENT_USER = 1
    HKEY_LOCAL_MACHINE = 2
    HKEY_CLASSES_ROOT = 3
    HKEY_USERS = 4
    HKEY_CURRENT_CONFIG = 5
    REG_SZ = 1
    REG_EXPAND_SZ = 2
    REG_DWORD = 4
    KEY_SET_VALUE = 2

    def __init__(self):
        self.store: dict[tuple[int, str], dict[str, tuple[int, object]]] = {}

    def OpenKey(self, hive, path, _reserved=0, access=0):  # noqa: N802 - winreg API names
        return (hive, path)

    def CloseKey(self, key):  # noqa: N802
        return None

    def EnumValue(self, key, index):  # noqa: N802
        entries = sorted(self.store.get(key, {}).items())
        if index >= len(entries):
            raise OSError("no more items")
        name, (kind, value) = entries[index]
        return name, value, kind

    def QueryValueEx(self, key, name):  # noqa: N802
        kind, value = self.store[key][name]
        return value, kind

    def SetValueEx(self, key, name, _reserved, kind, value):  # noqa: N802
        self.store.setdefault(key, {})[name] = (kind, value)

    def DeleteValue(self, key, name):  # noqa: N802
        if name not in self.store.get(key, {}):
            raise FileNotFoundError(name)
        del self.store[key][name]


# ── file operations ─────────────────────────────────────────────────────────

def test_copy_move_mkdir_trash_roundtrip(tmp_path):
    home = tmp_path
    src = home / "a.txt"
    src.write_text("alpha")
    copied = system_ops.copy_path(str(src), str(home / "b.txt"), home=home)
    assert copied["ok"] is True
    assert (home / "b.txt").read_text() == "alpha"

    refused = system_ops.copy_path(str(src), str(home / "b.txt"), home=home)
    assert refused["ok"] is False  # overwrite=False default

    moved = system_ops.move_path(str(home / "b.txt"), str(home / "sub" / "c.txt"), home=home)
    assert moved["ok"] is True
    assert not (home / "b.txt").exists()

    made = system_ops.mkdir_path(str(home / "newdir"), home=home)
    assert made["ok"] is True and (home / "newdir").is_dir()

    trashed_names: list[str] = []
    trashed = system_ops.trash_path(str(src), home=home, trash_fn=trashed_names.append)
    assert trashed["ok"] is True
    assert trashed_names == [str(src)]


def test_file_ops_reject_outside_roots(tmp_path):
    outside = Path("C:/Windows/win.ini") if Path("C:/Windows").is_dir() else Path("/etc/hosts")
    result = system_ops.copy_path(str(outside), str(tmp_path / "x.txt"), home=tmp_path)
    assert result["available"] is False


def test_search_files_recursive_bounded(tmp_path):
    docs = tmp_path / "Documents"
    (docs / "deep").mkdir(parents=True)
    (docs / "top-report.txt").write_text("x")
    (docs / "deep" / "nested-report.txt").write_text("x")
    (docs / "other.log").write_text("x")
    result = system_ops.search_files("documents", "report", home=tmp_path)
    assert result["available"] is True
    names = {f["name"] for f in result["files"]}
    assert names == {"top-report.txt", "nested-report.txt"}


def test_archive_create_and_list(tmp_path):
    folder = tmp_path / "bundle"
    folder.mkdir()
    (folder / "one.txt").write_text("1")
    (folder / "two.txt").write_text("2")
    created = system_ops.archive_create(str(folder), str(tmp_path / "out.zip"), home=tmp_path)
    assert created["ok"] is True
    assert created["entries"] == 2
    listed = system_ops.archive_list(str(tmp_path / "out.zip"), home=tmp_path)
    assert listed["available"] is True
    assert sorted(listed["entries"]) == ["one.txt", "two.txt"]
    assert zipfile.is_zipfile(tmp_path / "out.zip")


# ── personalization ─────────────────────────────────────────────────────────

def test_wallpaper_windows_fake_setter(tmp_path):
    image = tmp_path / "pic.png"
    image.write_bytes(b"x")
    seen: list[Path] = []
    result = system_ops.set_wallpaper(str(image), system_name="Windows", setter=lambda p: seen.append(p) or True, home=tmp_path)
    assert result["ok"] is True
    assert seen == [image.resolve()]


def test_wallpaper_rejects_non_image(tmp_path):
    text = tmp_path / "notes.txt"
    text.write_text("x")
    result = system_ops.set_wallpaper(str(text), system_name="Windows", setter=lambda p: True, home=tmp_path)
    assert result["ok"] is False


def test_appearance_windows_fake(tmp_path):
    assert system_ops.get_appearance(system_name="Windows", reg_reader=lambda name: 0)["mode"] == "dark"
    assert system_ops.get_appearance(system_name="Windows", reg_reader=lambda name: 1)["mode"] == "light"
    assert system_ops.get_appearance(system_name="Windows", reg_reader=lambda name: None)["mode"] == "unknown"
    written: list[int] = []
    result = system_ops.set_appearance("dark", system_name="Windows", reg_writer=written.append)
    assert result["ok"] is True
    assert written == [0]


def test_appearance_darwin_parser_and_set():
    assert system_ops._parse_bool_text("true") is True
    captured = {}

    def fake_runner(argv, **kwargs):
        captured["argv"] = argv
        return SimpleNamespace(returncode=0, stdout="true", stderr="")

    result = system_ops.set_appearance("dark", system_name="Darwin", runner=fake_runner)
    assert result["ok"] is True
    assert "dark mode true" in captured["argv"][-1]
    got = system_ops.get_appearance(system_name="Darwin", runner=fake_runner)
    assert got["mode"] == "dark"


def test_volume_parsers():
    assert system_ops._parse_percent("Volume: front-left: 32768 / 50% / -0.00 dB") == 50
    settings = system_ops._parse_osx_volume_settings("output volume:75, input volume:50, output muted:false")
    assert settings["percent"] == 75
    assert settings["muted"] is False


def test_set_volume_windows_media_keys_and_unsupported_set():
    presses: list[int] = []
    result = system_ops.set_volume("mute", system_name="Windows", key_fn=presses.append)
    assert result["ok"] is True
    assert presses == [0xAD]
    refused = system_ops.set_volume("set", level=40, system_name="Windows", key_fn=presses.append)
    assert refused["available"] is False
    assert "CoreAudio" in refused["reason"] or "media keys" in refused["reason"]


def test_set_volume_linux_pactl():
    calls: list[list[str]] = []

    def fake_runner(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkey = system_ops.shutil.which
    try:
        system_ops.shutil.which = lambda name: "/usr/bin/pactl" if name == "pactl" else None
        result = system_ops.set_volume("set", level=33, system_name="Linux", runner=fake_runner)
    finally:
        system_ops.shutil.which = monkey
    assert result["ok"] is True
    assert calls[0][:3] == ["pactl", "set-sink-volume", "@DEFAULT_SINK@"]
    assert calls[0][-1] == "33%"


# ── inventory parsers ───────────────────────────────────────────────────────

NETSH_SAMPLE = """
Interface name : Wi-Fi
    State                : connected
    SSID                 : HomeNet-5G
    BSSID                : aa:bb:cc:dd:ee:ff
    Channel              : 36
    Signal               : 82%
    Radio type           : 802.11ac
"""


def test_parse_netsh_wlan():
    parsed = system_ops._parse_netsh_wlan(NETSH_SAMPLE)
    assert parsed["ssid"] == "HomeNet-5G"
    assert parsed["signal_percent"] == 82
    assert parsed["channel"] == "36"


def test_wifi_linux_nmcli(monkeypatch):
    monkeypatch.setattr(system_ops.shutil, "which", lambda name: "/usr/bin/nmcli" if name == "nmcli" else None)

    def fake_runner(argv, **kwargs):
        return SimpleNamespace(returncode=0, stdout="no:CafeGuest:44:1\nyes:HomeNet:82:36\n", stderr="")

    result = system_ops.wifi_info(system_name="Linux", runner=fake_runner)
    assert result["available"] is True
    assert result["ssid"] == "HomeNet"
    assert result["signal_percent"] == 82


def test_parse_powercfg_and_pmset():
    parsed = system_ops._parse_powercfg_scheme(
        "Power Scheme GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  (Balanced)"
    )
    assert parsed["name"] == "Balanced"
    battery = system_ops._parse_pmset_battery("Now drawing from 'AC Power'\n -InternalBattery-0 (id=1)\t87%; charging;")
    assert battery["percent"] == 87
    assert battery["on_ac"] is True


def test_power_scheme_linux_sysfs(tmp_path):
    power = tmp_path / "power"
    power.mkdir()
    (power / "state").write_text("freeze mem disk\n")
    supply = tmp_path / "class" / "power_supply" / "BAT0"
    supply.mkdir(parents=True)
    (supply / "capacity").write_text("64\n")
    result = system_ops.power_scheme_info(system_name="Linux", sysfs_root=tmp_path)
    assert result["available"] is True
    assert result["sleep_states"] == ["freeze", "mem", "disk"]
    assert result["batteries"] == [{"name": "BAT0", "percent": 64}]


def test_startup_items_linux(tmp_path):
    auto = tmp_path / ".config" / "autostart"
    auto.mkdir(parents=True)
    (auto / "thing.desktop").write_text("[Desktop Entry]\nName=Thing\nExec=thing --go\n", encoding="utf-8")
    result = system_ops.startup_items(system_name="Linux", home=tmp_path)
    assert result["available"] is True
    assert result["items"][0]["name"] == "Thing"


def test_startup_items_windows_fake_reg():
    fake = FakeWinreg()
    fake.store[(FakeWinreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run")] = {
        "JARVIS ONE Gateway": (1, r'"C:\bots\start.cmd"')
    }
    fake.store[(FakeWinreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Run")] = {
        "SecurityHealth": (1, r"C:\Windows\sec.exe"),
    }
    result = system_ops.startup_items(
        system_name="Windows",
        home=Path("unused-test-home"),
        winreg_module=fake,
        startup_dirs=[],
    )
    names = {i["name"] for i in result["items"]}
    assert names == {"JARVIS ONE Gateway", "SecurityHealth"}


def test_startup_items_windows_includes_startup_folder(tmp_path):
    fake = FakeWinreg()
    startup = tmp_path / "Startup"
    startup.mkdir()
    (startup / "JARVIS.lnk").write_text("shortcut fixture", encoding="utf-8")
    (startup / "desktop.ini").write_text("", encoding="utf-8")

    result = system_ops.startup_items(
        system_name="Windows",
        winreg_module=fake,
        startup_dirs=[startup],
    )

    assert result["items"] == [
        {"name": "JARVIS", "command": str(startup / "JARVIS.lnk"), "source": str(startup)}
    ]


def test_defender_status_handles_success_and_invalid_class():
    success = system_ops.defender_status(
        system_name="Windows",
        runner=lambda *args, **kwargs: SimpleNamespace(
            returncode=0,
            stdout='{"RealTimeProtectionEnabled": true, "AntivirusEnabled": true}',
            stderr="",
        ),
    )
    assert success["available"] is True
    assert success["status"] == "protected"

    unavailable = system_ops.defender_status(
        system_name="Windows",
        runner=lambda *args, **kwargs: SimpleNamespace(
            returncode=0,
            stdout="Get-MpComputerStatus: Invalid class",
            stderr="",
        ),
    )
    assert unavailable["available"] is False
    assert unavailable["status"] == "unknown"


def test_parse_sc_and_systemctl_and_launchctl():
    sc = system_ops._parse_sc_query(
        "SERVICE_NAME: Spooler\n        TYPE               : 20  WIN32_SHARE_PROCESS\n        STATE              : 4  RUNNING\n",
        limit=10,
    )
    assert sc[0]["name"] == "Spooler"
    assert "RUNNING" in sc[0]["state"]

    units = system_ops._parse_systemctl_units("cron.service loaded active running Regular background\n", limit=10)
    assert units[0]["name"] == "cron.service"
    assert units[0]["active"] == "active"

    launch = system_ops._parse_launchctl_list("PID\tStatus\tLabel\n123\t0\tcom.example.agent\n", limit=10)
    assert launch[0]["name"] == "com.example.agent"


def test_parse_net_user_and_users_unix_fake():
    names = system_ops._parse_net_user(
        "User accounts for PC\n\n-------------------------------\nalice  bob\ncarol\nThe command completed successfully.\n"
    )
    assert [u["name"] for u in names] == ["alice", "bob", "carol"]

    fake_pwd = SimpleNamespace(
        getpwall=lambda: [
            SimpleNamespace(pw_name="root", pw_uid=0, pw_dir="/root", pw_shell="/bin/bash"),
            SimpleNamespace(pw_name="daemon", pw_uid=1, pw_dir="/usr/sbin", pw_shell="/usr/sbin/nologin"),
            SimpleNamespace(pw_name="alice", pw_uid=1000, pw_dir="/home/alice", pw_shell="/bin/bash"),
        ]
    )
    result = system_ops.users_list(system_name="Linux", pwd_module=fake_pwd)
    assert [u["name"] for u in result["users"]] == ["root", "alice"]


def test_tail_log(tmp_path):
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    (log_dir / "app.log").write_text("one\ntwo\nthree\n", encoding="utf-8")
    result = system_ops.tail_log("app.log", lines=2, log_dir=log_dir)
    assert result["available"] is True
    assert result["lines"] == ["two", "three"]
    escape = system_ops.tail_log("../secret.log", log_dir=log_dir)
    assert escape["available"] is False


# ── registry + env (fake winreg) ────────────────────────────────────────────

def _fake_with_key(entries):
    fake = FakeWinreg()
    fake.store[(FakeWinreg.HKEY_CURRENT_USER, r"Software\Test")] = entries
    return fake


def test_registry_read_skips_sensitive_values():
    fake = _fake_with_key(
        {
            "Theme": (1, "dark"),
            "ApiToken": (1, "s3cr3t"),
            "Blob": (3, b"\x01\x02"),
        }
    )
    result = system_ops.registry_read(r"HKCU\Software\Test", winreg_module=fake)
    assert result["available"] is True
    by_name = {v["name"]: v["value"] for v in result["values"]}
    assert by_name["Theme"] == "dark"
    assert "sensitive" in by_name["ApiToken"]
    assert "s3cr3t" not in str(result)
    assert "binary" in by_name["Blob"]


def test_registry_read_rejects_bad_root():
    result = system_ops.registry_read(r"HKXX\Software\Test", winreg_module=FakeWinreg())
    assert result["available"] is False


def test_user_env_set_and_unset_fake():
    fake = FakeWinreg()
    broadcasts: list[int] = []
    set_result = system_ops.user_env_set(
        "JARVIS_TEST_VAR", "hello",
        winreg_module=fake, broadcaster=lambda: broadcasts.append(1) or True,
    )
    assert set_result["ok"] is True
    assert set_result["action"] == "set"
    assert broadcasts == [1]
    stored = fake.store[(FakeWinreg.HKEY_CURRENT_USER, "Environment")]["JARVIS_TEST_VAR"]
    assert stored[1] == "hello"

    unset = system_ops.user_env_set(
        "JARVIS_TEST_VAR", "",
        winreg_module=fake, broadcaster=lambda: True,
    )
    assert unset["action"] == "unset"
    assert "JARVIS_TEST_VAR" not in fake.store[(FakeWinreg.HKEY_CURRENT_USER, "Environment")]


def test_user_env_set_invalid_name_and_non_windows():
    bad = system_ops.user_env_set("BAD-NAME", "x", winreg_module=FakeWinreg(), broadcaster=lambda: True)
    assert bad["available"] is False
    other = system_ops.user_env_set("OK_NAME", "x", system_name="Linux")
    assert other["available"] is False

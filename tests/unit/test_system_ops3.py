"""Round-2 system_ops tests: inventory parsers, pycaw volume, media keys."""

from __future__ import annotations

import json
from types import SimpleNamespace

from jarvis_one.platform import system_ops


def _runner_json(payload):
    def fake(argv, **kwargs):
        return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")

    return fake


def test_bluetooth_windows_powershell_json():
    runner = _runner_json([{"FriendlyName": "Mouse BT", "Status": "OK"}])
    result = system_ops.bluetooth_info(system_name="Windows", runner=runner)
    assert result["available"] is True
    assert result["devices"] == [{"name": "Mouse BT", "status": "OK"}]


def test_bluetooth_linux_parse(monkeypatch):
    monkeypatch.setattr(system_ops.shutil, "which", lambda name: "/usr/bin/bluetoothctl" if name == "bluetoothctl" else None)

    def fake_runner(argv, **kwargs):
        if "devices" in argv:
            return SimpleNamespace(returncode=0, stdout="Device AA:BB:CC:DD:EE:FF My Mouse\n", stderr="")
        return SimpleNamespace(returncode=0, stdout="Controller AA:BB\n\tPowered: yes\n", stderr="")

    result = system_ops.bluetooth_info(system_name="Linux", runner=fake_runner)
    assert result["powered"] is True
    assert result["devices"][0]["name"] == "My Mouse"


def test_displays_and_gpu_windows_json():
    runner = _runner_json([{"Name": "GPU X", "CurrentHorizontalResolution": 2560, "CurrentVerticalResolution": 1440, "DriverVersion": "1.2", "AdapterRAM": 123}])
    displays = system_ops.displays_info(system_name="Windows", runner=runner)
    assert displays["displays"][0]["width"] == 2560
    gpu = system_ops.gpu_info(system_name="Windows", runner=runner)
    assert gpu["gpus"][0]["driver_version"] == "1.2"


def test_parse_xrandr_and_spdisplays():
    displays = system_ops._parse_xrandr(
        "eDP-1 connected primary 1920x1080+0+0 (normal) 300mm x 200mm\nHDMI-1 disconnected\n"
    )
    assert displays == [{"name": "eDP-1", "primary": True, "width": 1920, "height": 1080}]

    mac = system_ops._parse_spdisplays("Chipset Model: Apple M1\nResolution: 2560 x 1440\n")
    assert mac == [{"name": "Apple M1", "width": 2560, "height": 1440}]


def test_parse_lpstat_and_printers_default(monkeypatch):
    printers = system_ops._parse_lpstat("printer Office is idle\nprinter Lab is printing\n")
    assert printers[0]["name"] == "Office"

    monkeypatch.setattr(system_ops.shutil, "which", lambda name: "/usr/bin/lpstat" if name == "lpstat" else None)

    def fake_runner(argv, **kwargs):
        if "-d" in argv:
            return SimpleNamespace(returncode=0, stdout="system default destination: Office\n", stderr="")
        return SimpleNamespace(returncode=0, stdout="printer Office is idle\n", stderr="")

    result = system_ops.printers_info(system_name="Linux", runner=fake_runner)
    assert result["printers"][0]["default"] is True


def test_parse_quser_who_w32tm():
    sessions = system_ops._parse_quser(" USERNAME              SESSIONNAME        ID  STATE   IDLE TIME  LOGON TIME\n des                   console             1  Active          none   13-12-2026 10:00\n")
    assert sessions[0]["user"] == "des"
    assert sessions[0]["state"] == "Active"
    assert sessions[0]["id"] == "1"

    who = system_ops._parse_who("alice  tty1  2026-12-13 10:00\n")
    assert who[0]["user"] == "alice"

    parsed = system_ops._parse_w32tm("Leap Indicator: 0\nSource: pool.ntp.org\nLast Successful Sync Time: 13-12-2026 10:00:00\n")
    assert parsed["source"] == "pool.ntp.org"


def test_time_info_windows_unavailable_service():
    def fake_runner(argv, **kwargs):
        return SimpleNamespace(returncode=1, stdout="The service has not been started. (0x80070426)", stderr="")

    result = system_ops.time_info(system_name="Windows", runner=fake_runner)
    assert result["available"] is True
    assert "not been started" in result["sync_status"]


def test_time_info_fast_local_clock_does_not_run_sync_probe():
    calls = []

    def fake_runner(*_args, **_kwargs):
        calls.append(True)
        raise AssertionError("sync-status probe must not run")

    result = system_ops.time_info(
        system_name="Windows",
        runner=fake_runner,
        sync_status=False,
    )

    assert result["available"] is True
    assert result["source"] == "local_clock"
    assert calls == []


def test_default_apps_windows_fake_reader():
    def reg_reader(hive, subkey, value_name):
        if "http" in subkey:
            return "MSEdgeHTM"
        return None

    result = system_ops.default_apps_info(system_name="Windows", reg_reader=reg_reader)
    assert result["defaults"]["browser_http"] == "MSEdgeHTM"
    assert result["defaults"]["mail"] is None


def test_connections_fake_psutil():
    conn1 = SimpleNamespace(pid=42, laddr=("127.0.0.1", 8000), raddr=(), status="LISTEN", type=1)
    conn2 = SimpleNamespace(pid=43, laddr=("192.168.1.2", 5000), raddr=("93.184.216.34", 443), status="ESTABLISHED", type=1)
    fake = SimpleNamespace(net_connections=lambda kind="inet": [conn1, conn2])
    all_conns = system_ops.connections_info(psutil_module=fake)
    assert all_conns["count"] == 2
    assert all_conns["connections"][0]["local"] == "127.0.0.1:8000"
    listening = system_ops.connections_info(state="LISTEN", psutil_module=fake)
    assert listening["count"] == 1


class _FakeEndpoint:
    def __init__(self):
        self.scalar = 0.4
        self.muted = False
        self.set_calls: list[tuple] = []

    def GetMasterVolumeLevelScalar(self):
        return self.scalar

    def SetMasterVolumeLevelScalar(self, value, _ctx):
        self.set_calls.append(("scalar", value))
        self.scalar = value

    def GetMute(self):
        return self.muted

    def SetMute(self, value, _ctx):
        self.set_calls.append(("mute", value))
        self.muted = bool(value)


class _FakeSpeakers:
    def __init__(self, endpoint):
        self.EndpointVolume = endpoint


def _fake_pycaw(endpoint):
    return SimpleNamespace(
        GetSpeakers=lambda: _FakeSpeakers(endpoint),
        GetAllDevices=lambda: [],
    )


def test_pycaw_volume_get_set_mute():
    endpoint = _FakeEndpoint()
    fake = _fake_pycaw(endpoint)
    got = system_ops.get_volume(system_name="Windows", pycaw_module=fake)
    assert got["available"] is True
    assert got["percent"] == 40

    set_result = system_ops.set_volume("set", level=75, system_name="Windows", pycaw_module=fake)
    assert set_result["ok"] is True
    assert endpoint.scalar == 0.75

    muted = system_ops.set_volume("mute", system_name="Windows", pycaw_module=fake)
    assert muted["muted"] is True

    up = system_ops.set_volume("up", system_name="Windows", pycaw_module=fake)
    assert up["percent"] == 81


def test_pycaw_unavailable_falls_back_to_media_keys():
    def broken_get_speakers():
        raise RuntimeError("Element not found")

    fake = SimpleNamespace(GetSpeakers=broken_get_speakers, GetAllDevices=lambda: [])
    presses: list[int] = []
    result = system_ops.set_volume("up", system_name="Windows", pycaw_module=fake, key_fn=presses.append)
    assert result["ok"] is True
    assert result["mechanism"] == "VK_VOLUME_* media key"
    assert presses == [0xAF]

    refused = system_ops.set_volume("set", level=50, system_name="Windows", pycaw_module=fake, key_fn=presses.append)
    assert refused["available"] is False  # absolute set needs the endpoint


def test_media_control_windows_and_linux_missing():
    presses: list[int] = []
    result = system_ops.media_control("next", system_name="Windows", key_fn=presses.append)
    assert result["ok"] is True
    assert presses == [0xB0]

    bad = system_ops.media_control("explode", system_name="Windows", key_fn=presses.append)
    assert bad["available"] is False


def test_fonts_tmp_dirs(tmp_path):
    fonts = tmp_path / "Fonts"
    fonts.mkdir()
    (fonts / "Alpha.ttf").write_bytes(b"x")
    (fonts / "Beta.otf").write_bytes(b"x")
    (fonts / "notes.txt").write_text("x")
    result = system_ops.fonts_info(system_name="Linux", font_dirs=[fonts], limit=1)
    assert result["count"] == 2
    assert result["fonts"] == ["Alpha.ttf"]


def test_parse_nvidia_smi():
    gpus = system_ops._parse_nvidia_smi("NVIDIA RTX 4090, 535.86, 24564\n")
    assert gpus[0]["name"] == "NVIDIA RTX 4090"
    assert gpus[0]["memory_total_mib"] == "24564"

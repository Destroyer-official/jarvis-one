"""Unit tests for the iot_esp32_wireguard plugin."""

from __future__ import annotations

import asyncio
import io
import json
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import SAFETY_LEVELS, PluginContext
from jarvis_one.plugins.iot_esp32_wireguard import Plugin as ExportedPlugin
from jarvis_one.plugins.iot_esp32_wireguard.plugin import (
    IotEsp32WireguardPlugin,
    _NoRedirectHandler,
    build_allowlisted_esp32_url,
    validate_esp32_base_url,
    validate_mqtt_topic,
    validate_wg_interface,
)

ENV_KEYS = (
    "JARVIS_ESP32_BASE_URL",
    "JARVIS_ESP32_ALLOWED_HOSTS",
    "JARVIS_ESP32_TOKEN",
    "JARVIS_ESP32_TIMEOUT",
    "JARVIS_MQTT_HOST",
    "JARVIS_MQTT_PORT",
    "JARVIS_MQTT_USER",
    "JARVIS_MQTT_PASSWORD",
    "JARVIS_MQTT_TLS",
    "JARVIS_WG_INTERFACE",
    "JARVIS_WG_CONFIG_DIR",
)


def _clear_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def _make_plugin(settings: dict[str, Any] | None = None) -> IotEsp32WireguardPlugin:
    plugin = IotEsp32WireguardPlugin()
    asyncio.run(plugin.setup(PluginContext(settings={"iot_esp32_wireguard": settings or {}}, events=EventBus())))
    return plugin


def _tool_map(plugin: IotEsp32WireguardPlugin) -> dict[str, Any]:
    return {spec.name: spec for spec in plugin.tools()}


def test_plugin_export_and_tool_schemas(monkeypatch: pytest.MonkeyPatch):
    _clear_env(monkeypatch)
    assert ExportedPlugin is IotEsp32WireguardPlugin
    plugin = _make_plugin()
    plugin.which_fn = lambda: {"wg": None, "wg_quick": None, "wireguard": None}
    specs = list(plugin.tools())
    expected = {
        "esp32.status",
        "esp32.call",
        "esp32.mqtt_publish",
        "wireguard.status",
        "wireguard.list_tunnels",
        "wireguard.tunnel_up",
        "wireguard.tunnel_down",
    }
    names = [spec.name for spec in specs]
    assert set(names) == expected
    assert len(names) == len(set(names))
    for spec in specs:
        assert spec.safety in SAFETY_LEVELS
        assert isinstance(spec.parameters, dict)
        assert spec.parameters.get("type") == "object"


def test_honest_unavailable_when_unconfigured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("JARVIS_WG_CONFIG_DIR", str(tmp_path / "missing-wg-dir"))
    plugin = _make_plugin()
    plugin.which_fn = lambda: {"wg": None, "wg_quick": None, "wireguard": None}

    h = plugin.health()
    assert h["available"] is False
    assert "JARVIS_ESP32_BASE_URL" in h["reason"]
    assert "WireGuard" in h["reason"]
    assert "JARVIS_MQTT_HOST" in h["reason"]
    assert h["mqtt"]["available"] is False
    assert h["mqtt"]["port"] == 1883
    assert h["mqtt"]["tls"] is False

    tools = _tool_map(plugin)
    esp_status = asyncio.run(tools["esp32.status"].handler())
    assert esp_status["available"] is False
    assert "JARVIS_ESP32_BASE_URL" in esp_status["missing"]

    esp_call = asyncio.run(tools["esp32.call"].handler(path="/status"))
    assert esp_call["available"] is False

    wg_status = asyncio.run(tools["wireguard.status"].handler())
    assert wg_status["available"] is False
    assert "wg" in wg_status["reason"]

    wg_list = asyncio.run(tools["wireguard.list_tunnels"].handler())
    assert wg_list["available"] is False

    wg_up = asyncio.run(tools["wireguard.tunnel_up"].handler(interface="wg0"))
    assert wg_up["available"] is False

    wg_down = asyncio.run(tools["wireguard.tunnel_down"].handler(interface="wg0"))
    assert wg_down["available"] is False


def test_esp32_ssrf_and_allowlist_guards(monkeypatch: pytest.MonkeyPatch):
    _clear_env(monkeypatch)
    base = "http://192.168.1.50:8080"

    assert build_allowlisted_esp32_url(base, "/api/relay?ch=1") == "http://192.168.1.50:8080/api/relay?ch=1"
    assert build_allowlisted_esp32_url(base, "status") == "http://192.168.1.50:8080/status"

    bad_paths = [
        "http://evil.com/steal",
        "https://192.168.1.50:8080/status",
        "//evil.com/steal",
        "file:///etc/passwd",
        "/api/../../etc/passwd",
        "/api\\evil",
        "/status\r\nX-Injected: 1",
        "/status#frag",
        "",
    ]
    for bad in bad_paths:
        with pytest.raises(ValueError):
            build_allowlisted_esp32_url(base, bad)

    for bad_base in (
        "file:///etc/passwd",
        "http://169.254.169.254",
        "http://user:pass@192.168.1.50",
        "http://192.168.1.50?foo=bar",
    ):
        with pytest.raises(ValueError):
            validate_esp32_base_url(bad_base)

    handler = _NoRedirectHandler()
    req = urllib.request.Request("http://192.168.1.50/status")
    with pytest.raises(urllib.error.HTTPError, match="Redirect blocked"):
        handler.redirect_request(req, None, 302, "Found", {}, "http://evil.com/")

    monkeypatch.setenv("JARVIS_ESP32_BASE_URL", base)
    plugin = _make_plugin()
    tools = _tool_map(plugin)

    blocked_method = asyncio.run(tools["esp32.call"].handler(path="/api/relay", method="DELETE"))
    assert blocked_method["blocked"] is True

    blocked_host = asyncio.run(tools["esp32.call"].handler(path="/api/relay", headers={"Host": "evil.com"}))
    assert blocked_host["blocked"] is True

    blocked_url = asyncio.run(tools["esp32.call"].handler(path="http://169.254.169.254/latest/meta-data/"))
    assert blocked_url["blocked"] is True


def test_esp32_call_get_post_and_status_probe(monkeypatch: pytest.MonkeyPatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("JARVIS_ESP32_BASE_URL", "http://192.168.1.50")
    monkeypatch.setenv("JARVIS_ESP32_TOKEN", "esp-secret-token")

    seen: list[urllib.request.Request] = []

    class FakeResp(io.BytesIO):
        def __init__(self, payload: dict[str, Any], status: int = 200):
            super().__init__(json.dumps(payload).encode("utf-8"))
            self.status = status
            self.headers = {"Content-Type": "application/json"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(req: urllib.request.Request, timeout=None, context=None):
        seen.append(req)
        assert timeout is not None and timeout > 0
        if req.get_method() == "GET":
            return FakeResp({"uptime_s": 123, "rssi": -55})
        return FakeResp({"relay": True}, status=200)

    plugin = _make_plugin()
    plugin.urlopen_fn = fake_urlopen
    tools = _tool_map(plugin)

    status = asyncio.run(tools["esp32.status"].handler(probe=True))
    assert status["available"] is True
    assert status["token_configured"] is True
    assert status["reachable"] is True
    assert "esp-secret-token" not in str(status)

    post_res = asyncio.run(
        tools["esp32.call"].handler(
            path="/api/relay",
            method="POST",
            body={"state": "on"},
        )
    )
    assert post_res["ok"] is True
    assert post_res["body"] == {"relay": True}
    assert seen[0].get_header("Authorization") == "Bearer esp-secret-token"
    assert seen[1].get_method() == "POST"
    assert json.loads(seen[1].data.decode("utf-8")) == {"state": "on"}


def test_wg_interface_validation():
    assert validate_wg_interface("wg0") == "wg0"
    assert validate_wg_interface("home_vpn-1.conf") == "home_vpn-1.conf"
    for bad in ("", "-f", "wg0; id", "wg0 && whoami", "../wg0"):
        with pytest.raises(ValueError):
            validate_wg_interface(bad)


def test_wireguard_status_list_and_elevation_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _clear_env(monkeypatch)
    cfg_dir = tmp_path / "wg"
    cfg_dir.mkdir()
    (cfg_dir / "home.conf").write_text("[Interface]\nPrivateKey=should-never-read\n", encoding="utf-8")
    (cfg_dir / "office.conf.dpapi").write_bytes(b"encrypted")
    monkeypatch.setenv("JARVIS_WG_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("JARVIS_WG_INTERFACE", "home")

    wg_show_out = (
        "interface: home\n"
        "  public key: PUBKEY123=\n"
        "  private key: (hidden)\n"
        "  listening port: 51820\n"
        "peer: PEERKEY456=\n"
        "  endpoint: 203.0.113.10:51820\n"
        "  latest handshake: 12 seconds ago\n"
    )
    commands: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        assert kwargs.get("shell") is False
        commands.append(list(cmd))
        if cmd[1:] == ["show", "home"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=wg_show_out, stderr="")
        if cmd[1:] == ["show", "interfaces"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="home\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    plugin = _make_plugin()
    plugin.which_fn = lambda: {"wg": "/usr/bin/wg", "wg_quick": "/usr/bin/wg-quick", "wireguard": None}
    plugin.run_fn = fake_run
    plugin.is_elevated_fn = lambda: False
    tools = _tool_map(plugin)

    status = asyncio.run(tools["wireguard.status"].handler())
    assert status["available"] is True
    assert status["active"] is True
    assert status["interfaces"][0]["name"] == "home"
    assert "private_key" not in status["interfaces"][0]
    assert status["interfaces"][0]["peers"][0]["public_key"] == "PEERKEY456="

    listed = asyncio.run(tools["wireguard.list_tunnels"].handler())
    assert listed["available"] is True
    assert listed["count"] == 2
    by_name = {t["name"]: t for t in listed["tunnels"]}
    assert by_name["home"]["active"] is True
    assert by_name["office"]["active"] is False
    assert "should-never-read" not in str(listed)

    # Non-elevated tunnel_up/down honestly reports requires_elevation.
    up_denied = asyncio.run(tools["wireguard.tunnel_up"].handler(interface="home"))
    assert up_denied["available"] is False
    assert up_denied["requires_elevation"] is True

    # Elevated POSIX wg-quick succeeds.
    plugin.is_elevated_fn = lambda: True
    up_ok = asyncio.run(tools["wireguard.tunnel_up"].handler(interface="home"))
    assert up_ok["ok"] is True
    assert commands[-1] == ["/usr/bin/wg-quick", "up", "home"]

    down_ok = asyncio.run(tools["wireguard.tunnel_down"].handler(interface="home"))
    assert down_ok["ok"] is True
    assert commands[-1] == ["/usr/bin/wg-quick", "down", "home"]

    # Windows wireguard.exe fallback succeeds when elevated.
    plugin.which_fn = lambda: {"wg": None, "wg_quick": None, "wireguard": r"C:\Program Files\WireGuard\wireguard.exe"}
    win_up = asyncio.run(tools["wireguard.tunnel_up"].handler(interface="home"))
    assert win_up["ok"] is True
    assert commands[-1] == [r"C:\Program Files\WireGuard\wireguard.exe", "/installtunnelservice", str(cfg_dir / "home.conf")]

    win_down = asyncio.run(tools["wireguard.tunnel_down"].handler(interface="home"))
    assert win_down["ok"] is True
    assert commands[-1] == [r"C:\Program Files\WireGuard\wireguard.exe", "/uninstalltunnelservice", "home"]


def test_mqtt_topic_validation():
    assert validate_mqtt_topic("home/esp32/relay/1") == "home/esp32/relay/1"
    for bad in (
        "",
        "   ",
        " home/esp32/relay",
        "home/esp32/relay ",
        "home/+/relay",
        "home/esp32/#",
        "home/esp32\x00/relay",
        "home/esp32\r\n/relay",
        "$SYS/broker/clients",
        "a/" + ("x" * 260),
    ):
        with pytest.raises(ValueError):
            validate_mqtt_topic(bad)


def test_mqtt_unavailable_when_host_or_paho_missing(monkeypatch: pytest.MonkeyPatch):
    _clear_env(monkeypatch)
    plugin = _make_plugin()
    tools = _tool_map(plugin)

    no_host = asyncio.run(tools["esp32.mqtt_publish"].handler(topic="home/light", payload="on"))
    assert no_host["available"] is False
    assert "JARVIS_MQTT_HOST" in no_host["missing"]

    monkeypatch.setenv("JARVIS_MQTT_HOST", "mqtt.lan.local")
    monkeypatch.setattr(
        "jarvis_one.plugins.iot_esp32_wireguard.plugin._try_import_paho_mqtt",
        lambda: None,
    )
    h = plugin.health()
    assert h["mqtt"]["available"] is False
    assert h["mqtt"]["paho_installed"] is False
    assert "paho-mqtt" in h["mqtt"]["reason"]

    no_paho = asyncio.run(tools["esp32.mqtt_publish"].handler(topic="home/light", payload="on"))
    assert no_paho["available"] is False
    assert "paho-mqtt" in no_paho["missing"]


def test_mqtt_publish_with_injected_factory_auth_and_tls(monkeypatch: pytest.MonkeyPatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("JARVIS_MQTT_HOST", "broker.lan.local")
    monkeypatch.setenv("JARVIS_MQTT_PORT", "8883")
    monkeypatch.setenv("JARVIS_MQTT_USER", "jarvis")
    monkeypatch.setenv("JARVIS_MQTT_PASSWORD", "super-secret")
    monkeypatch.setenv("JARVIS_MQTT_TLS", "true")

    events: list[tuple[str, Any]] = []

    class FakePublishInfo:
        rc = 0
        mid = 7

        def wait_for_publish(self, timeout=None):
            events.append(("wait", timeout))

    class FakeMqttClient:
        def username_pw_set(self, user, password=None):
            events.append(("auth", (user, password)))

        def tls_set(self):
            events.append(("tls", True))

        def connect(self, host, port, keepalive=60):
            events.append(("connect", (host, port, keepalive)))

        def publish(self, topic, payload=None, qos=0, retain=False):
            events.append(("publish", (topic, payload, qos, retain)))
            return FakePublishInfo()

        def disconnect(self):
            events.append(("disconnect", True))

    plugin = _make_plugin()
    plugin.mqtt_client_factory = FakeMqttClient
    plugin.which_fn = lambda: {"wg": None, "wg_quick": None, "wireguard": None}
    tools = _tool_map(plugin)

    h = plugin.health()
    assert h["available"] is True
    assert h["mqtt"]["available"] is True
    assert h["mqtt"]["port"] == 8883
    assert h["mqtt"]["tls"] is True
    assert h["mqtt"]["auth_configured"] is True
    assert "super-secret" not in str(h)

    blocked = asyncio.run(tools["esp32.mqtt_publish"].handler(topic="home/+/relay", payload="on"))
    assert blocked["blocked"] is True

    bad_qos = asyncio.run(tools["esp32.mqtt_publish"].handler(topic="home/relay", payload="on", qos=3))
    assert bad_qos["blocked"] is True

    ok = asyncio.run(
        tools["esp32.mqtt_publish"].handler(
            topic="home/esp32/relay",
            payload={"state": "on"},
            qos=1,
            retain=True,
        )
    )
    assert ok["ok"] is True
    assert ok["message_id"] == 7
    assert ok["tls"] is True
    assert ("auth", ("jarvis", "super-secret")) in events
    assert ("tls", True) in events
    assert ("publish", ("home/esp32/relay", json.dumps({"state": "on"}), 1, True)) in events
    assert events[-1] == ("disconnect", True)

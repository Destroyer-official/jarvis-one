"""Real-world IoT (ESP32 LAN HTTP, optional MQTT bridge) and WireGuard VPN plugin.

Pure Python stdlib implementation (`urllib.request`, `ssl`, `subprocess`,
`shutil`, `ctypes`, `ipaddress`) with zero extra mandatory pip dependencies.
Optional MQTT publishing (`esp32.mqtt_publish`) uses `paho-mqtt` when
installed and `JARVIS_MQTT_HOST` is configured.

Security & honesty contract:
- Never fabricates device responses, MQTT deliveries, tunnels, or availability.
- If `JARVIS_ESP32_BASE_URL`, `JARVIS_MQTT_HOST`, `paho-mqtt`, or WireGuard
  binaries (`wg`, `wg-quick`, `wireguard.exe`) are absent, `health()` and
  affected tools return `{"available": False, "reason": ...}` naming the exact
  env var / dependency / binary.
- `esp32.call` enforces an explicit host/port allowlist derived strictly from
  configured `JARVIS_ESP32_BASE_URL` (and optional `JARVIS_ESP32_ALLOWED_HOSTS`
  for exact host matching), blocks cloud metadata IPs, rejects arbitrary full
  URLs / path traversal / CRLF headers, and disables HTTP redirects to stop
  SSRF bypasses.
- `esp32.mqtt_publish` strictly validates publish topics against null bytes,
  control characters, and MQTT wildcards (`+`, `#`).
- WireGuard interface names are strictly validated before invoking subprocesses
  with `shell=False`. Non-elevated tunnel up/down requests fail honestly with
  `requires_elevation: True`.
"""

from __future__ import annotations

import asyncio
import ctypes
import json
import logging
import os
import posixpath
import re
import shutil
import ssl
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional

import yaml

from jarvis_one.platform.paths import REPO_ROOT
from jarvis_one.platform.plugin import JarvisPlugin, PluginContext, ToolSpec

logger = logging.getLogger("jarvis_one.plugins.iot_esp32_wireguard")

DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "require_approval": False,
    "wg_interface": "wg0",
    "esp32_timeout_seconds": 5.0,
    "wg_timeout_seconds": 10.0,
    "mqtt_port": 1883,
    "mqtt_tls": False,
    "mqtt_timeout_seconds": 5.0,
    "max_response_bytes": 262_144,
}

_CONTROL_RE = re.compile(r"[\r\n\x00]")
_WG_IFACE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
_MQTT_MAX_TOPIC_BYTES = 256
_MQTT_ALLOWED_QOS = frozenset({0, 1, 2})
_ALLOWED_HTTP_METHODS = frozenset({"GET", "POST"})
_BLOCKED_HOSTS = frozenset({
    "169.254.169.254",
    "metadata.google.internal",
    "metadata.azure.com",
})
_ELEVATION_MARKERS = (
    "access is denied",
    "permission denied",
    "operation not permitted",
    "must be run as root",
    "requires elevation",
    "administrator",
)


def _load_plugins_file(plugin_name: str) -> dict[str, Any]:
    path = REPO_ROOT / "configs" / "plugins.yaml"
    try:
        if not path.exists():
            return {}
        payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001
        logger.debug("Could not read %s: %s", path, exc)
        return {}
    entry = (payload.get("plugins") or {}).get(plugin_name) if isinstance(payload, dict) else None
    return dict(entry) if isinstance(entry, dict) else {}


def _is_elevated() -> bool:
    if os.name == "nt":
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:  # noqa: BLE001
            return False
    try:
        return os.geteuid() == 0
    except AttributeError:
        return False


def _default_wg_config_dir() -> Path:
    if os.name == "nt":
        return Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "WireGuard" / "Data" / "Configurations"
    return Path("/etc/wireguard")


def _find_wg_binaries() -> dict[str, Optional[str]]:
    wg = shutil.which("wg")
    wg_quick = shutil.which("wg-quick")
    wireguard = shutil.which("wireguard") or shutil.which("wireguard.exe")
    if os.name == "nt":
        pf = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "WireGuard"
        if not wg and (pf / "wg.exe").is_file():
            wg = str(pf / "wg.exe")
        if not wireguard and (pf / "wireguard.exe").is_file():
            wireguard = str(pf / "wireguard.exe")
    return {"wg": wg, "wg_quick": wg_quick, "wireguard": wireguard}


def _stderr_requires_elevation(stderr: str) -> bool:
    low = (stderr or "").lower()
    return any(marker in low for marker in _ELEVATION_MARKERS)


def validate_wg_interface(name: str) -> str:
    """Strictly validate a WireGuard interface name to prevent CLI injection."""
    clean = str(name or "").strip()
    if not _WG_IFACE_RE.fullmatch(clean):
        raise ValueError(
            f"Invalid WireGuard interface name {clean!r}: must be 1-32 chars matching [A-Za-z0-9._-] and start with alphanumeric"
        )
    return clean


def _parse_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    raw = str(value).strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off", ""):
        return False
    return default


def validate_mqtt_topic(topic: str) -> str:
    """Strictly validate an MQTT publish topic against null, control, and wildcard injection."""
    if not isinstance(topic, str):
        raise ValueError("MQTT topic must be a string")
    if _CONTROL_RE.search(topic):
        raise ValueError("Control characters and null bytes are forbidden in MQTT topic")
    clean = topic.strip()
    if not clean:
        raise ValueError("MQTT topic is required")
    if clean != topic:
        raise ValueError("MQTT topic must not have leading or trailing whitespace")
    if len(clean.encode("utf-8")) > _MQTT_MAX_TOPIC_BYTES:
        raise ValueError(f"MQTT topic exceeds maximum length of {_MQTT_MAX_TOPIC_BYTES} UTF-8 bytes")
    if "+" in clean or "#" in clean:
        raise ValueError("MQTT wildcard characters ('+' and '#') are forbidden in publish topics")
    if clean.startswith("$"):
        raise ValueError("System '$'-prefixed MQTT topics are forbidden for publish")
    return clean


def _try_import_paho_mqtt() -> Optional[Any]:
    try:
        import paho.mqtt.client as mqtt_client  # type: ignore[import-not-found]  # noqa: PLC0415

        return mqtt_client
    except ImportError:
        return None


def _effective_port(scheme: str, port: Optional[int]) -> int:
    if port is not None:
        return port
    return 443 if scheme == "https" else 80


def validate_esp32_base_url(base_url: str) -> tuple[str, str, int]:
    """Validate an explicit ESP32 base URL. Returns (normalized_origin, hostname_lower, effective_port)."""
    raw = str(base_url or "").strip()
    if not raw:
        raise ValueError("JARVIS_ESP32_BASE_URL is not configured")
    if _CONTROL_RE.search(raw):
        raise ValueError("Control characters are forbidden in JARVIS_ESP32_BASE_URL")
    parsed = urllib.parse.urlsplit(raw)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"Unsupported ESP32 URL scheme {parsed.scheme!r}; only http/https allowed")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Embedded credentials in JARVIS_ESP32_BASE_URL are forbidden; use JARVIS_ESP32_TOKEN")
    if not parsed.hostname:
        raise ValueError("JARVIS_ESP32_BASE_URL is missing a hostname")
    host = parsed.hostname.lower()
    if host in _BLOCKED_HOSTS:
        raise ValueError(f"Blocked metadata host {host!r} cannot be used as ESP32 target")
    if parsed.query or parsed.fragment:
        raise ValueError("JARVIS_ESP32_BASE_URL must not contain query or fragment components")
    port = _effective_port(scheme, parsed.port)
    host_display = f"[{host}]" if ":" in host else host
    default_port = 443 if scheme == "https" else 80
    origin = f"{scheme}://{host_display}" if port == default_port else f"{scheme}://{host_display}:{port}"
    return origin, host, port


def build_allowlisted_esp32_url(
    base_url: str,
    path: str,
    *,
    extra_allowed_hosts: Optional[set[str]] = None,
) -> str:
    """Resolve `path` strictly against allowlisted `base_url` and reject SSRF bypasses."""
    origin, base_host, base_port = validate_esp32_base_url(base_url)
    allowed_hosts = {base_host}
    if extra_allowed_hosts:
        allowed_hosts.update(h.strip().lower() for h in extra_allowed_hosts if h.strip())

    raw_path = str(path if path is not None else "").strip()
    if not raw_path:
        raise ValueError("path is required")
    if _CONTROL_RE.search(raw_path):
        raise ValueError("Control characters are forbidden in ESP32 path")
    if "\\" in raw_path:
        raise ValueError("Backslashes are forbidden in ESP32 path")
    if raw_path.startswith("//"):
        raise ValueError("Protocol-relative URLs are forbidden; pass a relative path like /status")

    path_split = urllib.parse.urlsplit(raw_path)
    if path_split.scheme or path_split.netloc:
        raise ValueError(
            "Absolute URLs are forbidden in esp32.call; pass a relative path on the allowlisted ESP32 host"
        )
    if path_split.fragment:
        raise ValueError("URL fragments are forbidden in ESP32 path")

    rel_path = path_split.path or "/"
    if not rel_path.startswith("/"):
        rel_path = "/" + rel_path
    # Reject explicit path traversal segments.
    raw_segments = rel_path.split("/")
    if any(seg == ".." for seg in raw_segments):
        raise ValueError("Path traversal ('..') is forbidden in ESP32 path")
    normalized_path = posixpath.normpath(rel_path)
    if not normalized_path.startswith("/"):
        normalized_path = "/" + normalized_path

    candidate = origin + normalized_path
    if path_split.query:
        candidate += "?" + path_split.query

    final = urllib.parse.urlsplit(candidate)
    final_scheme = final.scheme.lower()
    final_host = (final.hostname or "").lower()
    final_port = _effective_port(final_scheme, final.port)
    if final_scheme not in ("http", "https"):
        raise ValueError(f"Disallowed scheme {final_scheme!r}")
    if final_host in _BLOCKED_HOSTS or final_host not in allowed_hosts:
        raise ValueError(f"Host {final_host!r} is not in the ESP32 allowlist")
    if final_port != base_port:
        raise ValueError(f"Port {final_port} does not match allowlisted ESP32 port {base_port}")
    if final.username is not None or final.password is not None:
        raise ValueError("Credentials in resolved URL are forbidden")
    return candidate


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse HTTP redirects so a LAN device cannot 302-redirect to arbitrary hosts."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            f"Redirect blocked by SSRF guard ({code} -> refused)",
            headers,
            fp,
        )


def _default_urlopen(req: urllib.request.Request, *, timeout: float, context: ssl.SSLContext) -> Any:
    handlers: list[Any] = [_NoRedirectHandler()]
    if req.full_url.lower().startswith("https://"):
        handlers.append(urllib.request.HTTPSHandler(context=context))
    opener = urllib.request.build_opener(*handlers)
    return opener.open(req, timeout=timeout)


def _parse_wg_show(output: str) -> dict[str, Any]:
    """Parse human-readable `wg show` stdout into structured interfaces/peers."""
    interfaces: list[dict[str, Any]] = []
    current_iface: Optional[dict[str, Any]] = None
    current_peer: Optional[dict[str, Any]] = None
    for raw_line in (output or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("interface:"):
            iface_name = line.split(":", 1)[1].strip()
            current_iface = {"name": iface_name, "peers": []}
            interfaces.append(current_iface)
            current_peer = None
        elif line.startswith("peer:"):
            if current_iface is None:
                current_iface = {"name": "unknown", "peers": []}
                interfaces.append(current_iface)
            current_peer = {"public_key": line.split(":", 1)[1].strip()}
            current_iface["peers"].append(current_peer)
        elif ":" in line:
            k, v = line.split(":", 1)
            key = k.strip().lower().replace(" ", "_")
            val = v.strip()
            if key == "private_key":
                continue  # Never return private key material.
            if current_peer is not None:
                current_peer[key] = val
            elif current_iface is not None:
                current_iface[key] = val
    return {"interfaces": interfaces, "interface_count": len(interfaces)}


class IotEsp32WireguardPlugin(JarvisPlugin):
    """ESP32 allowlisted LAN HTTP client and WireGuard tunnel manager."""

    name = "iot_esp32_wireguard"
    version = "1.0.0"
    capabilities = ("iot", "esp32", "wireguard", "vpn", "networking")

    def __init__(self) -> None:
        self._ctx: Optional[PluginContext] = None
        self._settings_cfg: dict[str, Any] = {}
        self._file_cfg: dict[str, Any] = {}
        self.enabled: bool = True
        self.require_approval: bool = False
        self.esp32_timeout_seconds: float = float(DEFAULTS["esp32_timeout_seconds"])
        self.wg_timeout_seconds: float = float(DEFAULTS["wg_timeout_seconds"])
        self.mqtt_timeout_seconds: float = float(DEFAULTS["mqtt_timeout_seconds"])
        self.max_response_bytes: int = int(DEFAULTS["max_response_bytes"])
        # Injectable seams for unit tests.
        self.urlopen_fn: Callable[..., Any] = _default_urlopen
        self.which_fn: Callable[[], dict[str, Optional[str]]] = _find_wg_binaries
        self.run_fn: Callable[..., subprocess.CompletedProcess] = subprocess.run
        self.is_elevated_fn: Callable[[], bool] = _is_elevated
        self.mqtt_client_factory: Optional[Callable[[], Any]] = None

    async def setup(self, context: PluginContext) -> None:
        self._ctx = context
        file_cfg = _load_plugins_file(self.name)
        runtime_cfg = dict((context.settings or {}).get(self.name) or {})
        merged = dict(DEFAULTS)
        merged.update(file_cfg)
        merged.update(runtime_cfg)
        self._settings_cfg = runtime_cfg
        self._file_cfg = file_cfg
        self.enabled = bool(merged.get("enabled", True))
        self.require_approval = bool(merged.get("require_approval", False))
        try:
            self.esp32_timeout_seconds = max(
                0.5,
                min(float(os.environ.get("JARVIS_ESP32_TIMEOUT") or merged.get("esp32_timeout_seconds", 5.0)), 30.0),
            )
        except (TypeError, ValueError):
            self.esp32_timeout_seconds = float(DEFAULTS["esp32_timeout_seconds"])
        self.wg_timeout_seconds = max(1.0, min(float(merged.get("wg_timeout_seconds", 10.0) or 10.0), 60.0))
        self.max_response_bytes = max(
            1024,
            min(int(merged.get("max_response_bytes", DEFAULTS["max_response_bytes"]) or DEFAULTS["max_response_bytes"]), 4 * 1024 * 1024),
        )
        logger.info("iot_esp32_wireguard ready: enabled=%s", self.enabled)

    def _cfg(self, key: str, env_var: str, default: Any = "") -> Any:
        if key in self._settings_cfg and self._settings_cfg[key] not in (None, ""):
            return self._settings_cfg[key]
        env_val = os.environ.get(env_var)
        if env_val is not None and env_val != "":
            return env_val
        if key in self._file_cfg and self._file_cfg[key] not in (None, ""):
            return self._file_cfg[key]
        return default

    def _esp32_config(self) -> tuple[str, str, set[str]]:
        base_url = str(self._cfg("esp32_base_url", "JARVIS_ESP32_BASE_URL", "")).strip()
        token = str(self._cfg("esp32_token", "JARVIS_ESP32_TOKEN", ""))
        extra_raw = str(self._cfg("esp32_allowed_hosts", "JARVIS_ESP32_ALLOWED_HOSTS", "")).strip()
        extra_hosts = {part.strip().lower() for part in extra_raw.split(",") if part.strip()}
        return base_url, token, extra_hosts

    def _mqtt_config(self) -> tuple[str, int, str, str, bool, Optional[str]]:
        host = str(self._cfg("mqtt_host", "JARVIS_MQTT_HOST", "")).strip()
        raw_port = self._cfg("mqtt_port", "JARVIS_MQTT_PORT", DEFAULTS["mqtt_port"])
        port_error: Optional[str] = None
        port = int(DEFAULTS["mqtt_port"])
        try:
            parsed_port = int(raw_port)
            if 1 <= parsed_port <= 65535:
                port = parsed_port
            else:
                port_error = f"Invalid JARVIS_MQTT_PORT {parsed_port!r}: must be between 1 and 65535."
        except (TypeError, ValueError):
            port_error = f"Invalid JARVIS_MQTT_PORT {raw_port!r}: must be an integer."
        if host and _CONTROL_RE.search(host):
            port_error = "Control characters are forbidden in JARVIS_MQTT_HOST."
        user = str(self._cfg("mqtt_user", "JARVIS_MQTT_USER", ""))
        password = str(self._cfg("mqtt_password", "JARVIS_MQTT_PASSWORD", ""))
        use_tls = _parse_bool(self._cfg("mqtt_tls", "JARVIS_MQTT_TLS", DEFAULTS["mqtt_tls"]), default=False)
        return host, port, user, password, use_tls, port_error

    def _wg_interface(self, override: str = "") -> str:
        raw = str(override or "").strip() or str(self._cfg("wg_interface", "JARVIS_WG_INTERFACE", DEFAULTS["wg_interface"])).strip()
        return validate_wg_interface(raw)

    def _wg_config_dir(self) -> Path:
        raw = str(self._cfg("wg_config_dir", "JARVIS_WG_CONFIG_DIR", "")).strip()
        return Path(raw) if raw else _default_wg_config_dir()

    def health(self) -> dict[str, Any]:
        base_url, token, _extra = self._esp32_config()
        esp32_ok = False
        esp32_reason: Optional[str] = None
        esp32_host: Optional[str] = None
        esp32_port: Optional[int] = None
        if not base_url:
            esp32_reason = "JARVIS_ESP32_BASE_URL is not configured."
        else:
            try:
                _origin, esp32_host, esp32_port = validate_esp32_base_url(base_url)
                esp32_ok = True
            except ValueError as exc:
                esp32_reason = str(exc)

        binaries = self.which_fn()
        wg_ok = any(binaries.values())
        wg_reason: Optional[str] = None
        if not wg_ok:
            wg_reason = "No WireGuard CLI binary (wg, wg-quick, or wireguard.exe) found on PATH."

        mqtt_host, mqtt_port, mqtt_user, mqtt_password, mqtt_tls, mqtt_cfg_err = self._mqtt_config()
        paho_installed = self.mqtt_client_factory is not None or _try_import_paho_mqtt() is not None
        mqtt_ok = False
        mqtt_reason: Optional[str] = None
        if not mqtt_host:
            mqtt_reason = "JARVIS_MQTT_HOST is not configured."
        elif mqtt_cfg_err:
            mqtt_reason = mqtt_cfg_err
        elif not paho_installed:
            mqtt_reason = "Optional dependency paho-mqtt is not installed."
        else:
            mqtt_ok = True

        available = esp32_ok or wg_ok or mqtt_ok
        reason = None
        if not available:
            reason = " ".join(r for r in (esp32_reason, wg_reason, mqtt_reason) if r).strip()

        return {
            "available": available,
            "enabled": self.enabled,
            "reason": reason,
            "esp32": {
                "available": esp32_ok,
                "host": esp32_host,
                "port": esp32_port,
                "token_configured": bool(token),
                "timeout_seconds": self.esp32_timeout_seconds,
                "reason": esp32_reason,
            },
            "mqtt": {
                "available": mqtt_ok,
                "host": mqtt_host or None,
                "port": mqtt_port,
                "tls": mqtt_tls,
                "auth_configured": bool(mqtt_user or mqtt_password),
                "paho_installed": paho_installed,
                "reason": mqtt_reason,
            },
            "wireguard": {
                "available": wg_ok,
                "binaries": {k: bool(v) for k, v in binaries.items()},
                "default_interface": str(self._cfg("wg_interface", "JARVIS_WG_INTERFACE", DEFAULTS["wg_interface"])),
                "config_dir": str(self._wg_config_dir()),
                "elevated": self.is_elevated_fn(),
                "reason": wg_reason,
            },
        }

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                "esp32.status",
                "Report configured ESP32 target status and optionally probe its health endpoint.",
                self._tool_esp32_status,
                parameters={
                    "type": "object",
                    "properties": {
                        "probe": {"type": "boolean", "description": "If true, send a real GET request to probe_path."},
                        "probe_path": {"type": "string", "description": "Relative path to probe (default /status)."},
                    },
                    "required": [],
                },
                safety="safe",
                category="iot",
            ),
            ToolSpec(
                "esp32.call",
                "Send an HTTP GET or POST request to an allowlisted ESP32 LAN host path (no redirects, strict timeout).",
                self._tool_esp32_call,
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "Relative path on the allowlisted ESP32 host, e.g. /api/relay."},
                        "method": {"type": "string", "description": "HTTP method: GET or POST."},
                        "body": {"description": "Optional JSON object or string payload for POST requests."},
                        "headers": {"type": "object", "description": "Optional extra HTTP headers (Host is forbidden)."},
                        "timeout": {"type": "number", "description": "Optional timeout override in seconds (0.5-30.0)."},
                    },
                    "required": ["path"],
                },
                safety="caution",
                category="iot",
            ),
            ToolSpec(
                "esp32.mqtt_publish",
                "Publish a message to a validated MQTT topic (requires JARVIS_MQTT_HOST and optional paho-mqtt).",
                self._tool_esp32_mqtt_publish,
                parameters={
                    "type": "object",
                    "properties": {
                        "topic": {"type": "string", "description": "MQTT publish topic (no wildcards, null, or control chars)."},
                        "payload": {"description": "String, bytes, or JSON-serializable payload to publish."},
                        "qos": {"type": "integer", "description": "MQTT QoS level: 0, 1, or 2 (default 0)."},
                        "retain": {"type": "boolean", "description": "Whether broker should retain the message (default false)."},
                    },
                    "required": ["topic", "payload"],
                },
                safety="caution",
                category="iot",
            ),
            ToolSpec(
                "wireguard.status",
                "Inspect installed WireGuard binaries and live interface status via `wg show`.",
                self._tool_wireguard_status,
                parameters={
                    "type": "object",
                    "properties": {
                        "interface": {"type": "string", "description": "Optional interface name (defaults to JARVIS_WG_INTERFACE / wg0)."},
                    },
                    "required": [],
                },
                safety="safe",
                category="iot",
            ),
            ToolSpec(
                "wireguard.list_tunnels",
                "List WireGuard tunnel config files in JARVIS_WG_CONFIG_DIR and active interfaces.",
                self._tool_wireguard_list_tunnels,
                parameters={"type": "object", "properties": {}, "required": []},
                safety="safe",
                category="iot",
            ),
            ToolSpec(
                "wireguard.tunnel_up",
                "Bring up a WireGuard tunnel (requires wg-quick or wireguard.exe and admin/root privileges).",
                self._tool_wireguard_tunnel_up,
                parameters={
                    "type": "object",
                    "properties": {
                        "interface": {"type": "string", "description": "Tunnel interface name (default JARVIS_WG_INTERFACE / wg0)."},
                        "config_path": {"type": "string", "description": "Optional explicit path to a .conf file."},
                        "approved": {"type": "boolean", "description": "Approval flag when require_approval is enabled."},
                    },
                    "required": [],
                },
                safety="dangerous",
                category="iot",
            ),
            ToolSpec(
                "wireguard.tunnel_down",
                "Bring down a WireGuard tunnel (requires wg-quick or wireguard.exe and admin/root privileges).",
                self._tool_wireguard_tunnel_down,
                parameters={
                    "type": "object",
                    "properties": {
                        "interface": {"type": "string", "description": "Tunnel interface name (default JARVIS_WG_INTERFACE / wg0)."},
                        "approved": {"type": "boolean", "description": "Approval flag when require_approval is enabled."},
                    },
                    "required": [],
                },
                safety="dangerous",
                category="iot",
            ),
        ]

    # ── ESP32 tools ───────────────────────────────────────────────────────────

    async def _tool_esp32_status(self, probe: bool = False, probe_path: str = "/status") -> dict[str, Any]:
        base_url, token, extra_hosts = self._esp32_config()
        if not base_url:
            return {
                "available": False,
                "reason": "JARVIS_ESP32_BASE_URL is not configured. Set it to an explicit ESP32 LAN URL (e.g. http://192.168.1.50).",
                "missing": ["JARVIS_ESP32_BASE_URL"],
            }
        try:
            origin, host, port = validate_esp32_base_url(base_url)
        except ValueError as exc:
            return {"available": False, "reason": str(exc)}
        info: dict[str, Any] = {
            "available": True,
            "configured": True,
            "origin": origin,
            "host": host,
            "port": port,
            "token_configured": bool(token),
            "allowed_hosts": sorted({host} | extra_hosts),
            "timeout_seconds": self.esp32_timeout_seconds,
        }
        if probe:
            probe_result = await self._tool_esp32_call(path=probe_path or "/status", method="GET")
            info["probe"] = probe_result
            info["reachable"] = bool(probe_result.get("ok"))
        return info

    async def _tool_esp32_call(
        self,
        path: str = "",
        method: str = "GET",
        body: Any = None,
        headers: Optional[dict[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        base_url, token, extra_hosts = self._esp32_config()
        if not base_url:
            return {
                "available": False,
                "reason": "JARVIS_ESP32_BASE_URL is not configured.",
                "missing": ["JARVIS_ESP32_BASE_URL"],
            }
        upper_method = str(method or "GET").strip().upper()
        if upper_method not in _ALLOWED_HTTP_METHODS:
            return {
                "available": True,
                "ok": False,
                "blocked": True,
                "error": f"Method {upper_method!r} not allowed; only GET and POST are permitted.",
            }
        try:
            target_url = build_allowlisted_esp32_url(base_url, path, extra_allowed_hosts=extra_hosts)
        except ValueError as exc:
            return {"available": True, "ok": False, "blocked": True, "error": str(exc)}

        req_headers: dict[str, str] = {"Accept": "application/json, text/plain;q=0.9"}
        if headers:
            if not isinstance(headers, dict):
                return {"available": True, "ok": False, "blocked": True, "error": "headers must be a mapping"}
            for k, v in headers.items():
                sk, sv = str(k), str(v)
                if _CONTROL_RE.search(sk) or _CONTROL_RE.search(sv):
                    return {"available": True, "ok": False, "blocked": True, "error": "CR/LF/NUL characters forbidden in headers"}
                if sk.lower() == "host":
                    return {"available": True, "ok": False, "blocked": True, "error": "Overriding Host header is forbidden"}
                req_headers[sk] = sv
        if token and "authorization" not in {k.lower() for k in req_headers}:
            req_headers["Authorization"] = f"Bearer {token}"

        payload_bytes: Optional[bytes] = None
        if body is not None:
            if upper_method == "GET":
                return {"available": True, "ok": False, "error": "GET requests cannot include a request body"}
            if isinstance(body, (dict, list)):
                payload_bytes = json.dumps(body).encode("utf-8")
                req_headers.setdefault("Content-Type", "application/json")
            elif isinstance(body, (bytes, bytearray)):
                payload_bytes = bytes(body)
            else:
                payload_bytes = str(body).encode("utf-8")
                req_headers.setdefault("Content-Type", "text/plain; charset=utf-8")

        eff_timeout = self.esp32_timeout_seconds
        if timeout is not None:
            try:
                eff_timeout = max(0.5, min(float(timeout), 30.0))
            except (TypeError, ValueError):
                return {"available": True, "ok": False, "error": "timeout must be a number"}

        return await asyncio.to_thread(
            self._esp32_request_sync,
            target_url,
            upper_method,
            payload_bytes,
            req_headers,
            eff_timeout,
        )

    def _esp32_request_sync(
        self,
        url: str,
        method: str,
        data: Optional[bytes],
        headers: dict[str, str],
        timeout: float,
    ) -> dict[str, Any]:
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        ctx = ssl.create_default_context()
        started = time.perf_counter()
        try:
            with self.urlopen_fn(req, timeout=timeout, context=ctx) as resp:
                status = int(getattr(resp, "status", 200))
                resp_headers = getattr(resp, "headers", None)
                content_type = resp_headers.get("Content-Type", "") if resp_headers else ""
                raw = resp.read(self.max_response_bytes + 1)
            elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
            if len(raw) > self.max_response_bytes:
                return {
                    "available": True,
                    "ok": False,
                    "status_code": status,
                    "error": f"ESP32 response exceeded max_response_bytes ({self.max_response_bytes})",
                }
            text = raw.decode("utf-8", errors="replace")
            parsed: Any = text
            if "json" in content_type.lower() or text.lstrip().startswith(("{", "[")):
                try:
                    parsed = json.loads(text)
                except ValueError:
                    parsed = text
            return {
                "available": True,
                "ok": 200 <= status < 300,
                "status_code": status,
                "method": method,
                "url": url,
                "latency_ms": elapsed_ms,
                "content_type": content_type,
                "body": parsed,
            }
        except urllib.error.HTTPError as exc:
            return {
                "available": True,
                "ok": False,
                "status_code": int(exc.code),
                "method": method,
                "url": url,
                "error": f"HTTP {exc.code}: {exc.reason}",
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "available": True,
                "ok": False,
                "method": method,
                "url": url,
                "error": f"{type(exc).__name__}: {exc}",
            }

    # ── MQTT tool ─────────────────────────────────────────────────────────────

    async def _tool_esp32_mqtt_publish(
        self,
        topic: str = "",
        payload: Any = "",
        qos: int = 0,
        retain: bool = False,
    ) -> dict[str, Any]:
        host, port, user, password, use_tls, cfg_err = self._mqtt_config()
        if not host:
            return {
                "available": False,
                "reason": "JARVIS_MQTT_HOST is not configured. Set it to enable optional MQTT publishing.",
                "missing": ["JARVIS_MQTT_HOST"],
            }
        if cfg_err:
            return {"available": False, "ok": False, "error": cfg_err}
        try:
            clean_topic = validate_mqtt_topic(topic)
        except ValueError as exc:
            return {"available": True, "ok": False, "blocked": True, "error": str(exc)}

        if isinstance(qos, bool) or not isinstance(qos, int) or qos not in _MQTT_ALLOWED_QOS:
            return {"available": True, "ok": False, "blocked": True, "error": f"Invalid MQTT qos {qos!r}; must be 0, 1, or 2."}
        if not isinstance(retain, bool):
            return {"available": True, "ok": False, "blocked": True, "error": "retain must be a boolean."}

        if isinstance(payload, (dict, list)):
            wire_payload: str | bytes = json.dumps(payload)
        elif isinstance(payload, (bytes, bytearray)):
            wire_payload = bytes(payload)
        else:
            wire_payload = str(payload)

        factory = self.mqtt_client_factory
        if factory is None:
            paho_mod = _try_import_paho_mqtt()
            if paho_mod is None:
                return {
                    "available": False,
                    "reason": "Optional dependency paho-mqtt is not installed. Install paho-mqtt to use esp32.mqtt_publish.",
                    "missing": ["paho-mqtt"],
                }

            def _default_factory() -> Any:
                cb_api = getattr(paho_mod, "CallbackAPIVersion", None)
                if cb_api is not None and hasattr(cb_api, "VERSION2"):
                    return paho_mod.Client(cb_api.VERSION2)
                return paho_mod.Client()

            factory = _default_factory

        return await asyncio.to_thread(
            self._mqtt_publish_sync,
            factory,
            host,
            port,
            user,
            password,
            use_tls,
            clean_topic,
            wire_payload,
            qos,
            retain,
        )

    def _mqtt_publish_sync(
        self,
        factory: Callable[[], Any],
        host: str,
        port: int,
        user: str,
        password: str,
        use_tls: bool,
        topic: str,
        payload: str | bytes,
        qos: int,
        retain: bool,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        client: Any = None
        connected = False
        try:
            client = factory()
            if user or password:
                client.username_pw_set(user, password or None)
            if use_tls:
                client.tls_set()
            client.connect(host, port, keepalive=int(max(5.0, self.mqtt_timeout_seconds)))
            connected = True
            info = client.publish(topic, payload=payload, qos=qos, retain=retain)
            if info is not None and hasattr(info, "wait_for_publish"):
                info.wait_for_publish(timeout=self.mqtt_timeout_seconds)
            rc = getattr(info, "rc", 0)
            mid = getattr(info, "mid", None)
            elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
            ok = rc == 0
            result: dict[str, Any] = {
                "available": True,
                "ok": ok,
                "host": host,
                "port": port,
                "tls": use_tls,
                "topic": topic,
                "qos": qos,
                "retain": retain,
                "message_id": mid,
                "rc": rc,
                "latency_ms": elapsed_ms,
            }
            if not ok:
                result["error"] = f"MQTT publish failed with return code {rc}"
            return result
        except Exception as exc:  # noqa: BLE001
            return {
                "available": True,
                "ok": False,
                "host": host,
                "port": port,
                "topic": topic,
                "error": f"{type(exc).__name__}: {exc}",
            }
        finally:
            if connected and client is not None:
                try:
                    client.disconnect()
                except Exception:  # noqa: BLE001
                    pass

    # ── WireGuard tools ───────────────────────────────────────────────────────

    async def _tool_wireguard_status(self, interface: str = "") -> dict[str, Any]:
        binaries = self.which_fn()
        config_dir = self._wg_config_dir()
        if not any(binaries.values()):
            return {
                "available": False,
                "reason": "No WireGuard binary (wg, wg-quick, or wireguard.exe) found on PATH. Install WireGuard to manage tunnels.",
                "binaries": {k: bool(v) for k, v in binaries.items()},
                "config_dir": str(config_dir),
            }
        iface: Optional[str] = None
        if interface:
            try:
                iface = validate_wg_interface(interface)
            except ValueError as exc:
                return {"available": True, "ok": False, "error": str(exc)}
        else:
            env_iface = str(self._cfg("wg_interface", "JARVIS_WG_INTERFACE", "")).strip()
            if env_iface:
                try:
                    iface = validate_wg_interface(env_iface)
                except ValueError as exc:
                    return {"available": True, "ok": False, "error": str(exc)}

        wg_bin = binaries.get("wg")
        if not wg_bin:
            return {
                "available": True,
                "ok": False,
                "binaries": {k: bool(v) for k, v in binaries.items()},
                "config_dir": str(config_dir),
                "elevated": self.is_elevated_fn(),
                "reason": "wg CLI binary not found; cannot query live WireGuard handshake status.",
            }
        cmd = [wg_bin, "show", iface] if iface else [wg_bin, "show"]
        return await asyncio.to_thread(self._run_wg_show_sync, cmd, binaries, config_dir, iface)

    def _run_wg_show_sync(
        self,
        cmd: list[str],
        binaries: dict[str, Optional[str]],
        config_dir: Path,
        iface: Optional[str],
    ) -> dict[str, Any]:
        try:
            proc = self.run_fn(
                cmd,
                capture_output=True,
                text=True,
                timeout=self.wg_timeout_seconds,
                shell=False,
                check=False,
            )
        except Exception as exc:  # noqa: BLE001
            return {
                "available": True,
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
            }
        stdout = proc.stdout or ""
        stderr = (proc.stderr or "").strip()
        if proc.returncode != 0:
            if _stderr_requires_elevation(stderr):
                return {
                    "available": False,
                    "ok": False,
                    "requires_elevation": True,
                    "interface": iface,
                    "reason": f"Insufficient privileges to inspect WireGuard: {stderr}",
                }
            if "no such device" in stderr.lower() or "unable to access interface" in stderr.lower():
                return {
                    "available": True,
                    "ok": True,
                    "active": False,
                    "interface": iface,
                    "interfaces": [],
                    "detail": stderr,
                }
            return {
                "available": True,
                "ok": False,
                "interface": iface,
                "returncode": proc.returncode,
                "error": stderr or f"wg show exited with code {proc.returncode}",
            }
        parsed = _parse_wg_show(stdout)
        return {
            "available": True,
            "ok": True,
            "active": parsed["interface_count"] > 0,
            "interface": iface,
            "binaries": {k: bool(v) for k, v in binaries.items()},
            "config_dir": str(config_dir),
            **parsed,
        }

    async def _tool_wireguard_list_tunnels(self) -> dict[str, Any]:
        binaries = self.which_fn()
        config_dir = self._wg_config_dir()
        dir_exists = config_dir.is_dir()
        has_binary = any(binaries.values())
        if not has_binary and not dir_exists:
            return {
                "available": False,
                "reason": (
                    f"WireGuard CLI not found and config directory {config_dir} does not exist. "
                    "Install WireGuard or set JARVIS_WG_CONFIG_DIR."
                ),
                "config_dir": str(config_dir),
                "binaries": {k: bool(v) for k, v in binaries.items()},
            }
        return await asyncio.to_thread(self._list_tunnels_sync, binaries, config_dir, dir_exists)

    def _list_tunnels_sync(
        self,
        binaries: dict[str, Optional[str]],
        config_dir: Path,
        dir_exists: bool,
    ) -> dict[str, Any]:
        active_set: set[str] = set()
        wg_error: Optional[str] = None
        wg_bin = binaries.get("wg")
        if wg_bin:
            try:
                proc = self.run_fn(
                    [wg_bin, "show", "interfaces"],
                    capture_output=True,
                    text=True,
                    timeout=self.wg_timeout_seconds,
                    shell=False,
                    check=False,
                )
                if proc.returncode == 0:
                    active_set = {tok.strip() for tok in (proc.stdout or "").split() if tok.strip()}
                else:
                    wg_error = (proc.stderr or "").strip() or f"wg show interfaces exited {proc.returncode}"
            except Exception as exc:  # noqa: BLE001
                wg_error = f"{type(exc).__name__}: {exc}"

        tunnels: list[dict[str, Any]] = []
        seen: set[str] = set()
        config_read_error: Optional[str] = None
        if dir_exists:
            try:
                for entry in sorted(config_dir.iterdir()):
                    if not entry.is_file():
                        continue
                    if entry.name.endswith(".conf.dpapi"):
                        name = entry.name[: -len(".conf.dpapi")]
                    elif entry.suffix.lower() == ".conf":
                        name = entry.stem
                    else:
                        continue
                    seen.add(name)
                    tunnels.append(
                        {
                            "name": name,
                            "config_file": str(entry),
                            "active": name in active_set,
                        }
                    )
            except PermissionError as exc:
                config_read_error = f"Permission denied reading {config_dir}: {exc}"
            except OSError as exc:
                config_read_error = str(exc)

        for active_name in sorted(active_set - seen):
            tunnels.append({"name": active_name, "config_file": None, "active": True})

        return {
            "available": True,
            "ok": True,
            "config_dir": str(config_dir),
            "config_dir_exists": dir_exists,
            "count": len(tunnels),
            "tunnels": tunnels,
            "active_interfaces": sorted(active_set),
            "wg_error": wg_error,
            "config_read_error": config_read_error,
        }

    async def _tool_wireguard_tunnel_up(
        self,
        interface: str = "",
        config_path: str = "",
        approved: bool = False,
    ) -> dict[str, Any]:
        return await self._control_tunnel(action="up", interface=interface, config_path=config_path, approved=approved)

    async def _tool_wireguard_tunnel_down(
        self,
        interface: str = "",
        approved: bool = False,
    ) -> dict[str, Any]:
        return await self._control_tunnel(action="down", interface=interface, config_path="", approved=approved)

    async def _control_tunnel(
        self,
        *,
        action: str,
        interface: str,
        config_path: str,
        approved: bool,
    ) -> dict[str, Any]:
        if self.require_approval and not approved:
            return {
                "allowed": False,
                "decision": "approval_required",
                "reason": f"wireguard.tunnel_{action} requires approved=true",
            }
        try:
            iface = self._wg_interface(interface)
        except ValueError as exc:
            return {"available": True, "ok": False, "error": str(exc)}

        binaries = self.which_fn()
        wg_quick = binaries.get("wg_quick")
        wireguard_exe = binaries.get("wireguard")
        if not wg_quick and not wireguard_exe:
            return {
                "available": False,
                "reason": "Missing WireGuard tunnel control binary (wg-quick or wireguard.exe).",
                "binaries": {k: bool(v) for k, v in binaries.items()},
            }
        if not self.is_elevated_fn():
            return {
                "available": False,
                "requires_elevation": True,
                "interface": iface,
                "reason": f"Administrator/root privileges are required to bring WireGuard tunnel {iface!r} {action}.",
            }

        cmd: list[str]
        if wireguard_exe and not wg_quick:
            if action == "up":
                conf = Path(config_path) if config_path else (self._wg_config_dir() / f"{iface}.conf")
                if not conf.is_file():
                    return {"available": False, "ok": False, "reason": f"WireGuard config file not found: {conf}"}
                cmd = [wireguard_exe, "/installtunnelservice", str(conf)]
            else:
                cmd = [wireguard_exe, "/uninstalltunnelservice", iface]
        else:
            assert wg_quick is not None
            target = iface
            if action == "up" and config_path:
                conf = Path(config_path)
                if not conf.is_file():
                    return {"available": False, "ok": False, "reason": f"WireGuard config file not found: {conf}"}
                target = str(conf)
            cmd = [wg_quick, action, target]

        return await asyncio.to_thread(self._run_tunnel_cmd_sync, cmd, action, iface)

    def _run_tunnel_cmd_sync(self, cmd: list[str], action: str, iface: str) -> dict[str, Any]:
        try:
            proc = self.run_fn(
                cmd,
                capture_output=True,
                text=True,
                timeout=self.wg_timeout_seconds,
                shell=False,
                check=False,
            )
        except Exception as exc:  # noqa: BLE001
            return {"available": True, "ok": False, "interface": iface, "error": f"{type(exc).__name__}: {exc}"}
        stderr = (proc.stderr or "").strip()
        if proc.returncode != 0:
            if _stderr_requires_elevation(stderr):
                return {
                    "available": False,
                    "ok": False,
                    "requires_elevation": True,
                    "interface": iface,
                    "reason": f"Elevation required for wireguard.tunnel_{action}: {stderr}",
                }
            return {
                "available": True,
                "ok": False,
                "action": action,
                "interface": iface,
                "returncode": proc.returncode,
                "error": stderr or f"command exited with code {proc.returncode}",
            }
        return {
            "available": True,
            "ok": True,
            "action": action,
            "interface": iface,
            "output": (proc.stdout or "").strip(),
        }

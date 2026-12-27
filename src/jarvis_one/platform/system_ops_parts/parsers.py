"""Pure CLI/OS output parsers and formatting helpers for system_ops."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Optional

def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _parse_uninstall_entries(entries: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    apps: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in entries:
        name = str(entry.get("DisplayName") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        apps.append(
            {
                "name": name,
                "publisher": str(entry.get("Publisher") or ""),
                "version": str(entry.get("DisplayVersion") or ""),
                "install_location": str(entry.get("InstallLocation") or ""),
                "uninstall": str(entry.get("UninstallString") or "")[:300],
            }
        )
        if len(apps) >= limit:
            break
    apps.sort(key=lambda a: a["name"].lower())
    return apps


def _parse_desktop_entry(text: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in text.splitlines():
        if "=" not in line or line.startswith("#"):
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key in {"Name", "Exec", "Icon", "Comment"} and key not in fields:
            fields[key] = value.strip()
    return fields


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _osascript_quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _parse_bool_text(text: str) -> Optional[bool]:
    value = (text or "").strip().lower()
    if value in {"true", "1", "yes"}:
        return True
    if value in {"false", "0", "no"}:
        return False
    return None


def _parse_percent(text: str) -> Optional[int]:
    import re

    match = re.search(r"(\d+)\s*%", text or "")
    return int(match.group(1)) if match else None


def _parse_osx_volume_settings(text: str) -> dict[str, Any]:
    import re

    volume = re.search(r"output volume:(\d+)", text or "")
    muted = re.search(r"output muted:(true|false)", text or "")
    return {
        "available": True,
        "percent": int(volume.group(1)) if volume else None,
        "muted": (muted.group(1) == "true") if muted else None,
        "source": "osascript volume settings",
    }


def _parse_netsh_wlan(text: str) -> Optional[dict[str, Any]]:
    fields: dict[str, str] = {}
    for line in (text or "").splitlines():
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip()
        if key:
            fields.setdefault(key, value.strip())
    if "SSID" not in fields and "State" not in fields:
        return None
    signal = _parse_percent(fields.get("Signal", ""))
    return {
        "state": fields.get("State"),
        "ssid": fields.get("SSID"),
        "bssid": fields.get("BSSID"),
        "channel": fields.get("Channel"),
        "signal_percent": signal,
        "radio_type": fields.get("Radio type"),
        "interface": fields.get("Name"),
    }


def _parse_powercfg_scheme(text: str) -> Optional[dict[str, str]]:
    import re

    match = re.search(r"Power Scheme GUID:\s*([0-9a-fA-F-]{36})\s*\(([^)]+)\)", text or "")
    if not match:
        return None
    return {"guid": match.group(1), "name": match.group(2).strip()}


def _parse_pmset_battery(text: str) -> Optional[dict[str, Any]]:
    percent = _parse_percent(text or "")
    if percent is None:
        return None
    return {
        "percent": percent,
        "source": "pmset -g batt",
        "on_ac": "AC Power" in (text or ""),
        "charging": "charging" in (text or "").lower(),
    }


def _parse_run_entries(entries: dict[str, str], source: str) -> list[dict[str, str]]:
    return [
        {"name": name, "command": command, "source": source}
        for name, command in sorted(entries.items())
        if name and command
    ]


def _parse_sc_query(text: str, limit: int) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] = {}
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("SERVICE_NAME:"):
            if current.get("name"):
                entries.append(current)
            current = {"name": stripped.split(":", 1)[-1].strip()}
        elif stripped.startswith("STATE") and current:
            parts = stripped.split(":", 1)
            current["state"] = parts[-1].strip() if len(parts) > 1 else ""
        elif stripped.startswith("TYPE") and current:
            parts = stripped.split(":", 1)
            current["type"] = parts[-1].strip() if len(parts) > 1 else ""
    if current.get("name"):
        entries.append(current)
    return entries[:limit]


def _parse_systemctl_units(text: str, limit: int) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[0].endswith(".service"):
            entries.append({"name": parts[0], "load": parts[1], "active": parts[2], "sub": parts[3]})
        if len(entries) >= limit:
            break
    return entries


def _parse_launchctl_list(text: str, limit: int) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for line in (text or "").splitlines()[1:]:  # skip PID Status Label header
        parts = line.split(None, 2)
        if len(parts) == 3:
            entries.append({"pid": parts[0], "status": parts[1], "name": parts[2]})
        if len(entries) >= limit:
            break
    return entries


def _parse_net_user(text: str) -> list[dict[str, Any]]:
    lines = (text or "").splitlines()
    users: list[dict[str, Any]] = []
    in_list = False
    for line in lines:
        stripped = line.strip()
        if stripped and set(stripped) == {"-"}:
            in_list = True
            continue
        if not in_list:
            continue
        if not stripped or stripped.lower().startswith("the command completed"):
            break
        for token in stripped.split():
            users.append({"name": token})
    return users


def _parse_bluetoothctl_devices(text: str) -> list[dict[str, Any]]:
    devices: list[dict[str, Any]] = []
    for line in (text or "").splitlines():
        parts = line.strip().split(maxsplit=2)
        if len(parts) == 3 and parts[0] == "Device":
            devices.append({"address": parts[1], "name": parts[2]})
    return devices


def _parse_lpstat(text: str) -> list[dict[str, Any]]:
    printers: list[dict[str, Any]] = []
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("printer "):
            parts = stripped.split(maxsplit=2)
            if len(parts) >= 2:
                printers.append({"name": parts[1], "status": parts[2] if len(parts) > 2 else ""})
    return printers


def _parse_xrandr(text: str) -> list[dict[str, Any]]:
    import re

    displays: list[dict[str, Any]] = []
    for line in (text or "").splitlines():
        if " connected" not in line:
            continue
        parts = line.split()
        geometry = re.search(r"(\d+)x(\d+)\+", line)
        displays.append(
            {
                "name": parts[0] if parts else "",
                "primary": "primary" in line,
                "width": int(geometry.group(1)) if geometry else None,
                "height": int(geometry.group(2)) if geometry else None,
            }
        )
    return displays


def _parse_spdisplays(text: str) -> list[dict[str, Any]]:
    import re

    entries: list[dict[str, Any]] = []
    current_name: str | None = None
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("Chipset Model:") or stripped.startswith("Chipset:"):
            current_name = stripped.split(":", 1)[-1].strip()
        match = re.search(r"Resolution:\s*(\d+)\s*x\s*(\d+)", stripped)
        if match:
            entries.append(
                {"name": current_name or "", "width": int(match.group(1)), "height": int(match.group(2))}
            )
            current_name = None
    return entries


def _parse_nvidia_smi(text: str) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for line in (text or "").splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 3:
            entries.append({"name": parts[0], "driver_version": parts[1], "memory_total_mib": parts[2]})
    return entries


def _parse_quser(text: str) -> list[dict[str, Any]]:
    states = {"active", "disc", "idle", "listen", "conn", "curr"}
    sessions: list[dict[str, Any]] = []
    for line in (text or "").splitlines()[1:]:
        tokens = line.split()
        if len(tokens) < 2:
            continue
        state = next((t for t in tokens if t.lower() in states), None)
        session_id = next((t for t in tokens if t.isdigit()), None)
        sessions.append(
            {
                "user": tokens[0].lstrip(">"),
                "session": tokens[1] if session_id != tokens[1] else "",
                "id": session_id,
                "state": state,
            }
        )
    return sessions


def _parse_who(text: str) -> list[dict[str, Any]]:
    sessions: list[dict[str, Any]] = []
    for line in (text or "").splitlines():
        tokens = line.split()
        if len(tokens) >= 2:
            sessions.append({"user": tokens[0], "tty": tokens[1], "detail": " ".join(tokens[2:5])})
    return sessions


def _parse_w32tm(text: str) -> dict[str, Any]:
    fields: dict[str, str] = {}
    for line in (text or "").splitlines():
        if ":" in line:
            key, _, value = line.partition(":")
            fields[key.strip()] = value.strip()
    return {
        "source": fields.get("Source"),
        "last_successful_sync": fields.get("Last Successful Sync Time"),
        "leap_indicator": fields.get("Leap Indicator"),
    }


def _format_addr(addr: Any) -> Optional[str]:
    if not addr:
        return None
    try:
        ip, port = addr[0], addr[1]
        return f"{ip}:{port}"
    except Exception:  # noqa: BLE001
        return str(addr)

"""
Operating-system level operations shared by the `system_os` plugin and the
`jarvis system` / `jarvis service` CLI commands.

Everything here is local-first: no function downloads anything, probes the
network, or mutates the system unless its caller explicitly asks it to
(autostart/service install/remove, clipboard write, notifications, power).
Pure renderers (systemd unit, launchd plist, schtasks argv, desktop entry)
are kept separate from the functions that write files or run commands so
they can be unit-tested without touching the host.
"""

from __future__ import annotations

import base64
import hashlib
import getpass
import json
import locale
import os
import platform
import plistlib
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from .paths import ARTIFACTS_DIR, DATA_DIR, REPO_ROOT

MAX_OUTPUT_CHARS = 8_000
CLIPBOARD_MAX_CHARS = 100_000
AUTOSTART_LABEL = "com.jarvis.one.gateway"
SERVICE_NAME = "jarvis-one"
TASK_NAME = "JARVIS ONE Gateway"
RUN_VALUE_NAME = "JARVIS ONE Gateway"
WINDOWS_SERVICE_NAME = "JARVISOneGateway"
WINDOWS_SERVICE_DISPLAY = "JARVIS ONE Gateway"

USER_FOLDERS = {
    "home": "",
    "desktop": "Desktop",
    "documents": "Documents",
    "downloads": "Downloads",
    "pictures": "Pictures",
    "music": "Music",
    "videos": "Videos",
}

POWER_ACTIONS = ("sleep", "hibernate", "shutdown", "restart", "logoff", "lock")


def _psutil():
    try:
        import psutil

        return psutil
    except ImportError:
        return None


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def gateway_command() -> list[str]:
    """Argv that starts the gateway from a repo checkout."""
    return [sys.executable, "-m", "jarvis_one.cli.main", "up"]


def _windows_command_string(command: list[str]) -> str:
    """Command string that works from any cwd (schtasks/Run key start in System32)."""
    exe = command[0]
    rest = " ".join(command[1:])
    return f'cmd.exe /c cd /d "{REPO_ROOT}" && "{exe}" {rest}'.strip()


def windows_launcher_path() -> Path:
    return ARTIFACTS_DIR / "jarvis-one-gateway.cmd"


def render_windows_launcher(command: list[str]) -> str:
    exe = command[0]
    rest = " ".join(command[1:])
    return (
        "@echo off\r\n"
        f'cd /d "{REPO_ROOT}"\r\n'
        f'"{exe}" {rest}\r\n'
        "exit /b %ERRORLEVEL%\r\n"
    )


def _write_windows_launcher(command: list[str]) -> Path:
    path = windows_launcher_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_windows_launcher(command), encoding="utf-8")
    return path


# ── read-only system information ────────────────────────────────────────────

def get_system_info(psutil_module: Any = None) -> dict[str, Any]:
    psutil = psutil_module if psutil_module is not None else _psutil()
    info: dict[str, Any] = {
        "available": True,
        "psutil_available": psutil is not None,
        "os": platform.system(),
        "os_release": platform.release(),
        "os_version": platform.version(),
        "arch": platform.machine(),
        "python": platform.python_version(),
        "executable": sys.executable,
        "hostname": socket.gethostname(),
        "username": getpass.getuser(),
        "home": str(Path.home()),
        "shell": os.environ.get("SHELL") or os.environ.get("COMSPEC"),
        "pid": os.getpid(),
        "timezone": str(datetime.now().astimezone().tzinfo),
        "cpu": {"logical": os.cpu_count()},
        "memory": {},
        "disk": {},
    }
    root = str(Path(REPO_ROOT).anchor or REPO_ROOT)
    try:
        usage = shutil.disk_usage(root)
        info["disk"] = {
            "path": root,
            "total": usage.total,
            "used": usage.used,
            "free": usage.free,
            "percent": round(usage.used / usage.total * 100, 1) if usage.total else None,
        }
    except OSError:
        pass
    try:
        all_disks = list_disks(psutil_module=psutil).get("disks") or []
        if all_disks:
            info["disks"] = all_disks
    except Exception:  # noqa: BLE001
        pass

    if psutil is not None:
        try:
            info["cpu"]["physical"] = psutil.cpu_count(logical=False)
            info["cpu"]["percent"] = psutil.cpu_percent(interval=0.1)
        except Exception:  # noqa: BLE001
            pass
        try:
            mem = psutil.virtual_memory()
            info["memory"] = {
                "total": mem.total,
                "available": mem.available,
                "used": mem.used,
                "percent": mem.percent,
            }
        except Exception:  # noqa: BLE001
            pass
        try:
            boot = psutil.boot_time()
            info["boot_time"] = _iso(boot)
            info["uptime_seconds"] = int(time.time() - boot)
        except Exception:  # noqa: BLE001
            pass
        try:
            battery = psutil.sensors_battery()
            if battery is not None:
                info["battery"] = {
                    "percent": battery.percent,
                    "plugged": battery.power_plugged,
                    "secs_left": battery.secsleft if battery.secsleft and battery.secsleft > 0 else None,
                }
        except Exception:  # noqa: BLE001
            pass
    return info


def list_processes(
    limit: int = 50,
    name: str | None = None,
    sort: str = "memory",
    psutil_module: Any = None,
) -> dict[str, Any]:
    psutil = psutil_module if psutil_module is not None else _psutil()
    if psutil is None:
        return {"available": False, "reason": "psutil is not installed", "processes": []}
    limit = max(1, min(int(limit or 50), 200))
    needle = (name or "").lower()
    rows: list[dict[str, Any]] = []
    total_seen = 0
    for proc in psutil.process_iter(["pid", "name", "username", "memory_percent", "cpu_percent", "status"]):
        total_seen += 1
        info = proc.info or {}
        proc_name = str(info.get("name") or "")
        if needle and needle not in proc_name.lower():
            continue
        rows.append(
            {
                "pid": info.get("pid"),
                "name": proc_name,
                "username": info.get("username"),
                "status": info.get("status"),
                "memory_percent": round(float(info.get("memory_percent") or 0.0), 2),
                "cpu_percent": round(float(info.get("cpu_percent") or 0.0), 2),
            }
        )
    key = "cpu_percent" if sort == "cpu" else "memory_percent"
    rows.sort(key=lambda row: row[key], reverse=True)
    return {"available": True, "total_seen": total_seen, "processes": rows[:limit]}


def process_detail(pid: int, psutil_module: Any = None) -> dict[str, Any]:
    psutil = psutil_module if psutil_module is not None else _psutil()
    if psutil is None:
        return {"available": False, "reason": "psutil is not installed"}
    try:
        proc = psutil.Process(int(pid))
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": f"no such process: {exc}"}
    try:
        info = proc.as_dict(
            attrs=["pid", "name", "exe", "cmdline", "status", "username", "ppid", "num_threads"]
        )
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "pid": int(pid), "reason": f"access denied: {exc}"}
    cmdline = info.get("cmdline") or []
    result: dict[str, Any] = {
        "available": True,
        "pid": info.get("pid"),
        "name": info.get("name"),
        "exe": info.get("exe"),
        "cmdline": " ".join(str(c) for c in cmdline)[:500],
        "status": info.get("status"),
        "username": info.get("username"),
        "ppid": info.get("ppid"),
        "num_threads": info.get("num_threads"),
    }
    try:
        create = proc.create_time()
        result["create_time"] = _iso(create)
        result["runtime_seconds"] = int(time.time() - create)
    except Exception:  # noqa: BLE001
        pass
    try:
        mem = proc.memory_info()
        result["memory"] = {"rss": mem.rss, "vms": mem.vms}
    except Exception:  # noqa: BLE001
        pass
    try:
        result["cpu_percent"] = proc.cpu_percent(interval=0.0)
    except Exception:  # noqa: BLE001
        pass
    return result


def terminate_process(
    pid: int,
    *,
    force: bool = False,
    process_factory: Callable[[int], Any] | None = None,
    wait_seconds: float = 3.0,
    sleeper: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Terminate a process. The plugin layer owns the approval/critical-pid policy."""
    if process_factory is None:
        psutil = _psutil()
        if psutil is None:
            return {"available": False, "reason": "psutil is not installed"}
        process_factory = psutil.Process
    try:
        proc = process_factory(int(pid))
        name = proc.name()
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": f"no such process: {exc}"}
    try:
        proc.terminate()
        deadline = time.time() + wait_seconds
        while time.time() < deadline:
            if not proc.is_running():
                break
            sleeper(0.2)
        killed = False
        if proc.is_running() and force:
            proc.kill()
            killed = True
            sleeper(0.3)
        return {
            "available": True,
            "pid": int(pid),
            "name": name,
            "terminated": not proc.is_running(),
            "killed": killed,
        }
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "pid": int(pid), "name": name, "reason": str(exc)}


def list_disks(psutil_module: Any = None) -> dict[str, Any]:
    psutil = psutil_module if psutil_module is not None else _psutil()
    disks: list[dict[str, Any]] = []
    if psutil is not None:
        try:
            for part in psutil.disk_partitions(all=False):
                try:
                    usage = psutil.disk_usage(part.mountpoint)
                except OSError:
                    continue
                disks.append(
                    {
                        "device": part.device,
                        "mountpoint": part.mountpoint,
                        "fstype": part.fstype,
                        "total": usage.total,
                        "used": usage.used,
                        "free": usage.free,
                        "percent": usage.percent,
                    }
                )
        except Exception as exc:  # noqa: BLE001
            return {"available": False, "reason": str(exc), "disks": []}
        return {"available": True, "disks": disks}
    usage = shutil.disk_usage(REPO_ROOT.anchor or REPO_ROOT)
    disks.append(
        {
            "device": "",
            "mountpoint": str(REPO_ROOT.anchor or REPO_ROOT),
            "fstype": "",
            "total": usage.total,
            "used": usage.used,
            "free": usage.free,
            "percent": round(usage.used / usage.total * 100, 1) if usage.total else None,
        }
    )
    return {"available": True, "disks": disks, "note": "psutil unavailable; showing root filesystem only"}


def network_info(psutil_module: Any = None) -> dict[str, Any]:
    psutil = psutil_module if psutil_module is not None else _psutil()
    hostname = socket.gethostname()
    result: dict[str, Any] = {
        "available": True,
        "hostname": hostname,
        "interfaces": {},
        "note": "local interfaces only; no external probe was performed",
    }
    try:
        result["host_address"] = socket.gethostbyname(hostname)
    except OSError:
        result["host_address"] = None

    if psutil is not None:
        try:
            for iface, addrs in (psutil.net_if_addrs() or {}).items():
                result["interfaces"][iface] = [
                    {"family": str(addr.family), "address": addr.address}
                    for addr in addrs
                    if addr.address
                ]
            return result
        except Exception:  # noqa: BLE001
            pass
    sys_net = Path("/sys/class/net")
    if sys_net.is_dir():
        result["interfaces"] = {p.name: [] for p in sorted(sys_net.iterdir()) if p.is_dir()}
    return result


def user_info() -> dict[str, Any]:
    uid: Any = None
    gid: Any = None
    groups: list[str] = []
    if hasattr(os, "getuid"):
        uid = os.getuid()
    if hasattr(os, "getgid"):
        gid = os.getgid()
    try:
        import grp

        if gid is not None:
            groups = [g.gr_name for g in grp.getgrall() if str(gid) in [str(x) for x in g.gr_mem] or g.gr_gid == gid]
    except Exception:  # noqa: BLE001
        groups = []
    try:
        groups = list(os.getgrouplist(getpass.getuser(), gid)) if hasattr(os, "getgrouplist") and gid is not None else groups
    except Exception:  # noqa: BLE001
        pass
    try:
        loc = locale.getlocale()
    except Exception:  # noqa: BLE001
        loc = (None, None)
    return {
        "available": True,
        "username": getpass.getuser(),
        "uid": uid,
        "gid": gid,
        "groups": groups,
        "home": str(Path.home()),
        "shell": os.environ.get("SHELL") or os.environ.get("COMSPEC"),
        "cwd": str(Path.cwd()),
        "locale": f"{loc[0] or ''}/{loc[1] or ''}".strip("/"),
        "timezone": str(datetime.now().astimezone().tzinfo),
        "env_names": sorted(os.environ.keys()),
    }


# ── applications ────────────────────────────────────────────────────────────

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


def _windows_installed_apps(limit: int) -> list[dict[str, Any]]:
    import winreg

    subkeys = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    entries: list[dict[str, Any]] = []
    for hive, key_path in subkeys:
        try:
            key = winreg.OpenKey(hive, key_path)
        except OSError:
            continue
        try:
            index = 0
            while True:
                try:
                    sub_name = winreg.EnumKey(key, index)
                except OSError:
                    break
                index += 1
                try:
                    sub = winreg.OpenKey(key, sub_name)
                except OSError:
                    continue
                entry: dict[str, Any] = {}
                for value_name in ("DisplayName", "Publisher", "DisplayVersion", "InstallLocation", "UninstallString"):
                    try:
                        value, _ = winreg.QueryValueEx(sub, value_name)
                        entry[value_name] = value
                    except OSError:
                        pass
                winreg.CloseKey(sub)
                if entry.get("DisplayName"):
                    entries.append(entry)
        finally:
            winreg.CloseKey(key)
    return _parse_uninstall_entries(entries, limit)


def _macos_installed_apps(limit: int, apps_dir: Path) -> list[dict[str, Any]]:
    if not apps_dir.is_dir():
        return []
    apps = [
        {"name": p.name, "path": str(p), "publisher": "", "version": "", "install_location": str(apps_dir)}
        for p in sorted(apps_dir.iterdir())
        if p.suffix == ".app"
    ]
    return apps[:limit]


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


def _linux_installed_apps(limit: int, dirs: list[Path]) -> list[dict[str, Any]]:
    apps: list[dict[str, Any]] = []
    seen: set[str] = set()
    for directory in dirs:
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.desktop")):
            try:
                fields = _parse_desktop_entry(path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
            name = fields.get("Name", "")
            if not name or name in seen:
                continue
            seen.add(name)
            apps.append(
                {
                    "name": name,
                    "publisher": "",
                    "version": "",
                    "install_location": str(path),
                    "exec": fields.get("Exec", "")[:300],
                }
            )
            if len(apps) >= limit:
                return apps
    return apps


def installed_apps(
    limit: int = 200,
    system_name: str | None = None,
    home: Path | None = None,
    apps_dir: Path | None = None,
    desktop_dirs: list[Path] | None = None,
) -> dict[str, Any]:
    limit = max(1, min(int(limit or 200), 1000))
    system_name = system_name or platform.system()
    home = home or Path.home()
    try:
        if system_name == "Windows":
            apps = _windows_installed_apps(limit)
            source = "windows-registry-uninstall"
        elif system_name == "Darwin":
            apps = _macos_installed_apps(limit, apps_dir or Path("/Applications"))
            source = "/Applications"
        else:
            dirs = desktop_dirs or [
                home / ".local/share/applications",
                Path("/usr/local/share/applications"),
                Path("/usr/share/applications"),
            ]
            apps = _linux_installed_apps(limit, dirs)
            source = "desktop-entries"
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": str(exc), "apps": [], "source": system_name}
    return {"available": True, "source": source, "count": len(apps), "apps": apps}


def close_app_window(app: str) -> dict[str, Any]:
    """Request a normal close and wait for the original window handle to disappear."""

    if platform.system() != "Windows":
        return {"ok": False, "available": False, "error": "Window closing requires Windows"}
    import psutil
    import win32con
    import win32gui
    import win32process

    name = app.strip().casefold().removesuffix(".exe")
    name = {"google chrome": "chrome", "microsoft edge": "msedge", "edge": "msedge",
            "mozilla firefox": "firefox"}.get(name, name)
    listing = running_windows(limit=500)
    if not listing["available"] or len(listing["windows"]) >= 500:
        return {"ok": False, "error": "Could not verify the complete window list"}
    matches = []
    for window in listing["windows"]:
        try:
            process = psutil.Process(window["pid"])
            if process.name().casefold() == name + ".exe" and process.pid != os.getpid():
                matches.append((window["hwnd"], process))
        except psutil.Error:
            continue
    if len(matches) != 1:
        return {"ok": False, "error": f"Found {len(matches)} matching visible windows. No close request sent."}
    hwnd, process = matches[0]
    try:
        if not process.is_running() or win32process.GetWindowThreadProcessId(hwnd)[1] != process.pid:
            return {"ok": False, "error": "Window identity changed before closing"}
        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if not win32gui.IsWindow(hwnd):
                return {"ok": True, "closed": True, "app": name, "pid": process.pid}
            time.sleep(0.05)
        return {"ok": False, "error": "Window still open. Check for an unsaved-work prompt."}
    except Exception as exc:
        return {"ok": False, "error": f"Window close unverified: {exc}"}


def running_windows(
    limit: int = 100,
    system_name: str | None = None,
    psutil_module: Any = None,
) -> dict[str, Any]:
    limit = max(1, min(int(limit or 100), 500))
    system_name = system_name or platform.system()
    if system_name == "Windows":
        try:
            import win32gui
            import win32process

            windows: list[dict[str, Any]] = []

            def callback(hwnd, _):  # noqa: ANN001
                if win32gui.IsWindowVisible(hwnd):
                    title = win32gui.GetWindowText(hwnd)
                    if title:
                        _, pid = win32process.GetWindowThreadProcessId(hwnd)
                        windows.append({"hwnd": hwnd, "pid": pid, "title": title})
                return True

            win32gui.EnumWindows(callback, None)
            return {"available": True, "source": "win32-visible-windows", "windows": windows[:limit]}
        except Exception as exc:  # noqa: BLE001
            return {"available": False, "source": "win32-visible-windows", "reason": str(exc), "windows": []}
    listing = list_processes(limit=limit, psutil_module=psutil_module)
    windows = [
        {"pid": p["pid"], "title": "", "name": p["name"]}
        for p in listing.get("processes", [])
    ]
    return {
        "available": listing.get("available", False),
        "source": "psutil-processes (no window enumeration on this platform)",
        "windows": windows,
        "reason": listing.get("reason"),
    }


def _folder_targets(folder: str, home_path: Path) -> list[Path]:
    """Return valid existing folder paths for a user folder (handles Windows OneDrive Desktop/Documents)."""
    rel = USER_FOLDERS[folder]
    candidates = [(home_path / rel).resolve()]
    if folder in {"desktop", "documents", "pictures"}:
        onedrive = (home_path / "OneDrive" / rel).resolve()
        if onedrive not in candidates:
            candidates.append(onedrive)
    out: list[Path] = []
    for cand in candidates:
        if not (cand == home_path or home_path in cand.parents):
            continue
        if cand.is_dir():
            out.append(cand)
    return out


def list_user_files(
    folder: str = "home",
    query: str = "",
    limit: int = 50,
    home: Path | None = None,
    *,
    full_pc_access: bool = False,
) -> dict[str, Any]:
    raw_folder = str(folder or "home").strip()
    folder_key = raw_folder.lower()
    home_path = (home or Path.home()).resolve()
    if folder_key in USER_FOLDERS:
        primary = (home_path / USER_FOLDERS[folder_key]).resolve()
        if not (primary == home_path or home_path in primary.parents):
            return {"available": False, "reason": "folder escapes the user home directory", "files": []}
        targets = _folder_targets(folder_key, home_path)
    else:
        custom = _resolve_within(raw_folder, home_path, full_pc_access=full_pc_access)
        if custom is None or not custom.is_dir():
            return {
                "available": False,
                "reason": (
                    f"folder not found: {raw_folder!r}"
                    if full_pc_access
                    else f"unknown folder {raw_folder!r}; choices: {', '.join(sorted(USER_FOLDERS))} or valid repo/home dir"
                ),
                "files": [],
            }
        primary = custom
        targets = [custom]
    if not targets:
        return {"available": False, "reason": f"folder does not exist: {primary}", "folder": raw_folder, "files": []}
    import fnmatch as _fnmatch

    limit = max(1, min(int(limit or 50), 200))
    needle = (query or "").strip().lower()
    use_glob = any(ch in needle for ch in ("*", "?"))
    rows: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for target in targets:
        try:
            entries = list(target.iterdir())
        except OSError:
            continue
        for entry in entries:
            try:
                key = str(entry.resolve())
            except OSError:
                key = str(entry)
            if key in seen_paths:
                continue
            seen_paths.add(key)
            if needle:
                name_low = entry.name.lower()
                if not (_fnmatch.fnmatch(name_low, needle) if use_glob else (needle in name_low)):
                    continue
            try:
                stat = entry.stat()
                rows.append(
                    {
                        "name": entry.name,
                        "path": str(entry),
                        "is_dir": entry.is_dir(),
                        "size": stat.st_size if entry.is_file() else None,
                        "modified": _iso(stat.st_mtime),
                        "_mtime": stat.st_mtime,
                    }
                )
            except OSError:
                continue
    rows.sort(key=lambda r: r["_mtime"], reverse=True)
    for row in rows:
        row.pop("_mtime", None)
    return {"available": True, "folder": folder, "path": str(targets[0]), "files": rows[:limit]}


# ── clipboard & notifications ───────────────────────────────────────────────

def _run_capture(argv: list[str], *, runner: Callable[..., Any], input_text: str | None = None):
    return runner(
        argv,
        capture_output=True,
        text=True,
        timeout=15,
        input=input_text,
        check=False,
    )


def clipboard_read(
    system_name: str | None = None,
    runner: Callable[..., Any] = subprocess.run,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    system_name = system_name or platform.system()
    env = os.environ if env is None else env
    try:
        if system_name == "Windows":
            import win32clipboard

            win32clipboard.OpenClipboard()
            try:
                if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_UNICODETEXT):
                    text = win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT) or ""
                else:
                    text = ""
            finally:
                win32clipboard.CloseClipboard()
        elif system_name == "Darwin":
            result = _run_capture(["pbpaste"], runner=runner)
            if result.returncode != 0:
                return {"available": False, "reason": f"pbpaste exited {result.returncode}"}
            text = result.stdout or ""
        else:
            if env.get("WAYLAND_DISPLAY") and shutil.which("wl-paste"):
                result = _run_capture(["wl-paste", "--no-newline"], runner=runner)
            elif shutil.which("xclip"):
                result = _run_capture(["xclip", "-selection", "clipboard", "-o"], runner=runner)
            elif shutil.which("xsel"):
                result = _run_capture(["xsel", "--clipboard", "--output"], runner=runner)
            else:
                return {"available": False, "reason": "no clipboard tool found (wl-paste/xclip/xsel)"}
            if result.returncode != 0:
                return {"available": False, "reason": f"clipboard tool exited {result.returncode}"}
            text = result.stdout or ""
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": str(exc)}
    truncated = len(text) > CLIPBOARD_MAX_CHARS
    return {
        "available": True,
        "text": text[:CLIPBOARD_MAX_CHARS],
        "chars": len(text),
        "truncated": truncated,
    }


def clipboard_write(
    text: str,
    system_name: str | None = None,
    runner: Callable[..., Any] = subprocess.run,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    system_name = system_name or platform.system()
    env = os.environ if env is None else env
    value = "" if text is None else str(text)
    try:
        if system_name == "Windows":
            import win32clipboard

            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardData(win32clipboard.CF_UNICODETEXT, value)
            finally:
                win32clipboard.CloseClipboard()
        elif system_name == "Darwin":
            result = _run_capture(["pbcopy"], runner=runner, input_text=value)
            if result.returncode != 0:
                return {"available": False, "reason": f"pbcopy exited {result.returncode}"}
        else:
            if env.get("WAYLAND_DISPLAY") and shutil.which("wl-copy"):
                argv = ["wl-copy"]
            elif shutil.which("xclip"):
                argv = ["xclip", "-selection", "clipboard"]
            elif shutil.which("xsel"):
                argv = ["xsel", "--clipboard", "--input"]
            else:
                return {"available": False, "reason": "no clipboard tool found (wl-copy/xclip/xsel)"}
            result = _run_capture(argv, runner=runner, input_text=value)
            if result.returncode != 0:
                return {"available": False, "reason": f"clipboard tool exited {result.returncode}"}
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": str(exc)}
    return {"available": True, "chars": len(value)}


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _osascript_quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def notify(
    title: str,
    message: str,
    system_name: str | None = None,
    runner: Callable[..., Any] = subprocess.run,
) -> dict[str, Any]:
    system_name = system_name or platform.system()
    title = (title or "JARVIS ONE")[:200]
    message = (message or "")[:1000]
    try:
        if system_name == "Windows":
            script = (
                "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] > $null; "
                "$template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
                "[Windows.UI.Notifications.ToastTemplateType]::ToastText02); "
                "$texts = $template.GetElementsByTagName('text'); "
                f"$texts[0].AppendChild($template.CreateTextNode({_ps_quote(title)})) > $null; "
                f"$texts[1].AppendChild($template.CreateTextNode({_ps_quote(message)})) > $null; "
                "$toast = [Windows.UI.Notifications.ToastNotification]::new($template); "
                "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('JARVIS ONE').Show($toast)"
            )
            result = runner(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                capture_output=True, text=True, timeout=20, check=False,
            )
            mechanism = "windows-toast (PowerShell/WinRT)"
        elif system_name == "Darwin":
            script = f'display notification {_osascript_quote(message)} with title {_osascript_quote(title)}'
            result = runner(["osascript", "-e", script], capture_output=True, text=True, timeout=15, check=False)
            mechanism = "osascript notification"
        elif shutil.which("notify-send"):
            result = runner(["notify-send", title, message], capture_output=True, text=True, timeout=15, check=False)
            mechanism = "notify-send"
        else:
            return {"available": False, "reason": "notify-send is not installed"}
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": str(exc)}
    if result.returncode != 0:
        detail = (getattr(result, "stderr", "") or "").strip()[:300]
        return {"available": False, "mechanism": mechanism, "reason": f"exit {result.returncode}: {detail}"}
    return {"available": True, "mechanism": mechanism}


def open_target(
    target: str,
    system_name: str | None = None,
    runner: Callable[..., Any] = subprocess.run,
    opener: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """Open a URL or existing local path with the platform handler. Validates first."""
    import urllib.parse

    system_name = system_name or platform.system()
    value = (target or "").strip()
    if not value:
        return {"available": False, "reason": "target must not be empty"}
    if system_name.lower() == "windows":
        import re

        normalized_path = str(_normalize_path_input(value))
        if re.match(r"^[a-zA-Z]:[\\/]", normalized_path):
            raw_path = normalized_path
        elif normalized_path.startswith(("\\\\", "//")):
            raw_path = normalized_path
        else:
            raw_path = ""
        if raw_path:
            if not Path(raw_path).exists():
                return {"available": False, "ok": False, "reason": f"path does not exist: {raw_path}"}
            kind = "path"
            try:
                if opener is not None:
                    opener(raw_path)
                    mechanism = "injected-opener"
                else:
                    os.startfile(raw_path)  # noqa: S606 - validated local path
                    mechanism = "os.startfile"
            except Exception as exc:  # noqa: BLE001
                return {"available": False, "ok": False, "reason": str(exc)}
            return {"available": True, "ok": True, "kind": kind, "target": raw_path, "mechanism": mechanism}
        if os.name != "nt" and Path(normalized_path).exists():
            raw_path = normalized_path
            kind = "path"
            try:
                if opener is not None:
                    opener(raw_path)
                    mechanism = "injected-opener"
                else:
                    os.startfile(raw_path)  # noqa: S606 - validated local path
                    mechanism = "os.startfile"
            except Exception as exc:  # noqa: BLE001
                return {"available": False, "ok": False, "reason": str(exc)}
            return {"available": True, "ok": True, "kind": kind, "target": raw_path, "mechanism": mechanism}
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme in {"http", "https"}:
        kind = "url"
    elif parsed.scheme.lower() in {"ms-settings", "shell"}:
        kind = "uri"
    elif parsed.scheme in {"", "file"}:
        raw_path = parsed.path if parsed.scheme == "file" else value
        if Path(raw_path).exists():
            kind = "path"
        elif system_name == "Windows":
            from .app_resolver import get_app_resolver

            resolved_app = get_app_resolver().resolve(value)
            if resolved_app is None:
                return {"available": False, "ok": False, "reason": f"path or installed app not found: {raw_path}"}
            value = resolved_app.target
            kind = f"app:{resolved_app.source}"
            try:
                if opener is not None:
                    opener(value)
                    mechanism = "injected-opener"
                elif resolved_app.kind == "uwp" or value.lower().startswith("shell:"):
                    runner(["explorer.exe", value], capture_output=True, text=True, timeout=10, check=False)
                    mechanism = "explorer-appsfolder"
                else:
                    os.startfile(value)  # noqa: S606 - resolved installed app
                    mechanism = "os.startfile"
            except Exception as exc:  # noqa: BLE001
                return {"available": False, "ok": False, "reason": str(exc)}
            return {
                "available": True,
                "ok": True,
                "kind": kind,
                "app": resolved_app.to_dict(),
                "target": value,
                "mechanism": mechanism,
            }
        else:
            return {"available": False, "reason": f"path does not exist: {raw_path}"}
    else:
        return {"available": False, "reason": f"unsupported scheme {parsed.scheme!r}; use http(s) URL or a local path"}

    try:
        if opener is not None:
            opener(value)
            mechanism = "injected-opener"
        elif system_name == "Windows":
            os.startfile(value)  # noqa: S606 - validated target above
            mechanism = "os.startfile"
        elif system_name == "Darwin":
            result = runner(["open", value], capture_output=True, text=True, timeout=15, check=False)
            if result.returncode != 0:
                return {"available": False, "reason": f"open exited {result.returncode}"}
            mechanism = "open"
        elif shutil.which("xdg-open"):
            result = runner(["xdg-open", value], capture_output=True, text=True, timeout=15, check=False)
            if result.returncode != 0:
                return {"available": False, "reason": f"xdg-open exited {result.returncode}"}
            mechanism = "xdg-open"
        else:
            return {"available": False, "reason": "xdg-open is not installed"}
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": str(exc)}
    host = parsed.netloc if kind == "url" else None
    return {"available": True, "kind": kind, "host": host, "mechanism": mechanism}


# ── power ───────────────────────────────────────────────────────────────────

def power_plan(action: str, system_name: str | None = None) -> dict[str, Any]:
    action = (action or "").lower()
    if action not in POWER_ACTIONS:
        raise ValueError(f"unknown power action {action!r}; choices: {', '.join(POWER_ACTIONS)}")
    system_name = system_name or platform.system()
    plans: dict[str, dict[str, list[str]]] = {
        "Windows": {
            "sleep": [
                "powershell.exe",
                "-NoProfile",
                "-Command",
                "Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.Application]::SetSuspendState('Suspend', $false, $false)",
            ],
            "hibernate": [
                "powershell.exe",
                "-NoProfile",
                "-Command",
                "Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.Application]::SetSuspendState('Hibernate', $false, $false)",
            ],
            "shutdown": ["shutdown", "/s", "/t", "0"],
            "restart": ["shutdown", "/r", "/t", "0"],
            "logoff": ["shutdown", "/l"],
            "lock": ["rundll32.exe", "user32.dll,LockWorkStation"],
        },
        "Darwin": {
            "sleep": ["pmset", "sleepnow"],
            "hibernate": ["pmset", "sleepnow"],
            "shutdown": ["shutdown", "-h", "now"],
            "restart": ["shutdown", "-r", "now"],
            "logoff": ["osascript", "-e", 'tell application "System Events" to log out'],
            "lock": ["pmset", "displaysleepnow"],
        },
        "Linux": {
            "sleep": ["systemctl", "suspend"],
            "hibernate": ["systemctl", "hibernate"],
            "shutdown": ["systemctl", "poweroff"],
            "restart": ["systemctl", "reboot"],
            "logoff": ["systemctl", "exit"],
            "lock": ["loginctl", "lock-session"],
        },
    }
    table = plans.get(system_name)
    if table is None:
        return {"available": False, "action": action, "reason": f"unsupported platform {system_name!r}", "argv": []}
    return {
        "available": True,
        "action": action,
        "platform": system_name,
        "argv": table[action],
        "note": "shutdown/restart may require elevation and can fail with an honest error",
    }


def execute_power(
    action: str,
    system_name: str | None = None,
    runner: Callable[..., Any] = subprocess.run,
) -> dict[str, Any]:
    plan = power_plan(action, system_name=system_name)
    if not plan.get("available"):
        return plan
    try:
        result = runner(plan["argv"], capture_output=True, text=True, timeout=30, check=False)
        return {
            "available": True,
            "ok": result.returncode == 0,
            "action": plan["action"],
            "argv": plan["argv"],
            "returncode": result.returncode,
            "stderr": (getattr(result, "stderr", "") or "")[:500],
            "note": "exit code 0 only means the command was accepted by the OS",
        }
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "action": plan["action"], "argv": plan["argv"], "reason": str(exc)}


# ── autostart (per-user login entry) ────────────────────────────────────────

def render_desktop_entry(command: list[str]) -> str:
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=JARVIS ONE Gateway\n"
        "Comment=Start the JARVIS ONE gateway at login\n"
        f"Exec={shlex.join(command)}\n"
        f"Path={REPO_ROOT}\n"
        "Terminal=false\n"
        "X-GNOME-Autostart-enabled=true\n"
        "Hidden=false\n"
    )


def render_launchd_plist(
    command: list[str],
    label: str = AUTOSTART_LABEL,
    *,
    keep_alive: bool = False,
) -> str:
    payload: dict[str, Any] = {
        "Label": label,
        "ProgramArguments": list(command),
        "WorkingDirectory": str(REPO_ROOT),
        "RunAtLoad": True,
        "StandardOutPath": str(REPO_ROOT / "data" / "logs" / "gateway-stdout.log"),
        "StandardErrorPath": str(REPO_ROOT / "data" / "logs" / "gateway-stderr.log"),
    }
    if keep_alive:
        payload["KeepAlive"] = True
    return plistlib.dumps(payload).decode("utf-8")


def autostart_paths(system_name: str | None = None, home: Path | None = None) -> dict[str, Any]:
    system_name = system_name or platform.system()
    home = home or Path.home()
    if system_name == "Linux":
        return {"system": "Linux", "file": home / ".config/autostart/jarvis-one-gateway.desktop", "mechanism": "XDG autostart .desktop"}
    if system_name == "Darwin":
        return {"system": "Darwin", "file": home / "Library/LaunchAgents" / f"{AUTOSTART_LABEL}.plist", "mechanism": "launchd LaunchAgent"}
    return {"system": system_name, "file": None, "mechanism": "HKCU Run registry key"}


def autostart_get(system_name: str | None = None, home: Path | None = None) -> dict[str, Any]:
    system_name = system_name or platform.system()
    paths = autostart_paths(system_name, home)
    if system_name == "Windows":
        try:
            import winreg

            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run")
            try:
                value, _ = winreg.QueryValueEx(key, RUN_VALUE_NAME)
                return {"available": True, "installed": True, "command": value, **_public_paths(paths)}
            except FileNotFoundError:
                return {"available": True, "installed": False, "command": None, **_public_paths(paths)}
            finally:
                winreg.CloseKey(key)
        except Exception as exc:  # noqa: BLE001
            return {"available": False, "reason": str(exc), **_public_paths(paths)}
    target: Path = paths["file"]
    installed = target.exists()
    command = None
    if installed:
        try:
            text = target.read_text(encoding="utf-8", errors="replace")
            if system_name == "Darwin":
                data = plistlib.loads(text.encode("utf-8"))
                command = " ".join(str(c) for c in data.get("ProgramArguments", []))
            else:
                for line in text.splitlines():
                    if line.startswith("Exec="):
                        command = line[len("Exec="):]
        except Exception:  # noqa: BLE001
            command = None
    return {"available": True, "installed": installed, "command": command, **_public_paths(paths)}


def _public_paths(paths: dict[str, Any]) -> dict[str, Any]:
    return {
        "system": paths["system"],
        "path": None if paths.get("file") is None else str(paths["file"]),
        "mechanism": paths["mechanism"],
    }


def autostart_set(
    command: list[str] | None = None,
    system_name: str | None = None,
    home: Path | None = None,
) -> dict[str, Any]:
    system_name = system_name or platform.system()
    command = list(command or gateway_command())
    paths = autostart_paths(system_name, home)
    if system_name == "Windows":
        try:
            import winreg

            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Run",
                0,
                winreg.KEY_SET_VALUE,
            )
            try:
                launcher = _write_windows_launcher(command)
                winreg.SetValueEx(key, RUN_VALUE_NAME, 0, winreg.REG_SZ, f'"{launcher}"')
            finally:
                winreg.CloseKey(key)
            return {"available": True, "installed": True, **_public_paths(paths)}
        except Exception as exc:  # noqa: BLE001
            return {"available": False, "reason": str(exc), **_public_paths(paths)}
    target: Path = paths["file"]
    content = (
        render_launchd_plist(command, keep_alive=False)
        if system_name == "Darwin"
        else render_desktop_entry(command)
    )
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    except OSError as exc:
        return {"available": False, "reason": str(exc), **_public_paths(paths)}
    return {"available": True, "installed": True, **_public_paths(paths)}


def autostart_remove(system_name: str | None = None, home: Path | None = None) -> dict[str, Any]:
    system_name = system_name or platform.system()
    paths = autostart_paths(system_name, home)
    if system_name == "Windows":
        try:
            import winreg

            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Run",
                0,
                winreg.KEY_SET_VALUE,
            )
            try:
                try:
                    winreg.DeleteValue(key, RUN_VALUE_NAME)
                    removed = True
                except FileNotFoundError:
                    removed = False
            finally:
                winreg.CloseKey(key)
            return {"available": True, "installed": False, "removed": removed, **_public_paths(paths)}
        except Exception as exc:  # noqa: BLE001
            return {"available": False, "reason": str(exc), **_public_paths(paths)}
    target: Path = paths["file"]
    removed = target.exists()
    try:
        if removed:
            target.unlink()
    except OSError as exc:
        return {"available": False, "reason": str(exc), **_public_paths(paths)}
    return {"available": True, "installed": False, "removed": removed, **_public_paths(paths)}


# ── background service (per-user) ───────────────────────────────────────────

def render_systemd_user_unit(command: list[str]) -> str:
    return (
        "[Unit]\n"
        "Description=JARVIS ONE gateway\n"
        "After=network.target\n\n"
        "[Service]\n"
        "Type=simple\n"
        f"WorkingDirectory={REPO_ROOT}\n"
        f"ExecStart={shlex.join(command)}\n"
        "Restart=on-failure\n"
        "RestartSec=3\n\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )


def windows_schtasks_argv(
    command: list[str],
    action: str = "create",
    launcher_path: Path | str | None = None,
) -> list[str]:
    if action == "delete":
        return ["schtasks", "/delete", "/tn", TASK_NAME, "/f"]
    target = f'"{launcher_path}"' if launcher_path else _windows_command_string(command)
    return [
        "schtasks", "/create",
        "/tn", TASK_NAME,
        "/tr", target,
        "/sc", "ONLOGON",
        "/f",
    ]


def windows_service_script_path() -> str:
    """Absolute path of the ctypes SCM service host script (source or wheel)."""
    import importlib.util

    spec = importlib.util.find_spec("jarvis_one.platform.winservice")
    if spec is not None and spec.origin:
        return str(Path(spec.origin))
    return str(REPO_ROOT / "src" / "jarvis_one" / "platform" / "winservice.py")


def windows_service_sc_argv(
    action: str = "install",
    python_exe: str | None = None,
    script_path: str | None = None,
) -> list[list[str]]:
    """sc.exe argv for the true Windows Service mechanism (needs elevation)."""
    if action == "uninstall":
        return [
            ["sc.exe", "stop", WINDOWS_SERVICE_NAME],
            ["sc.exe", "delete", WINDOWS_SERVICE_NAME],
        ]
    exe = str(python_exe or sys.executable)
    script = str(script_path or windows_service_script_path())
    binpath = f'"{exe}" "{script}" serve'
    # NOTE: "binPath=" must be its own argv token. As a single token
    # ("binPath= <value>") sc.exe stores a leading space in ImagePath and
    # SCM then refuses to start the service (error 87).
    return [
        [
            "sc.exe", "create", WINDOWS_SERVICE_NAME,
            "binPath=", binpath,
            "start=", "auto",
            "DisplayName=", WINDOWS_SERVICE_DISPLAY,
        ],
        ["sc.exe", "start", WINDOWS_SERVICE_NAME],
    ]


def windows_service_sc_config_argv(
    python_exe: str | None = None,
    script_path: str | None = None,
) -> list[str]:
    """sc.exe config argv to update an existing service's binary path."""
    exe = str(python_exe or sys.executable)
    script = str(script_path or windows_service_script_path())
    binpath = f'"{exe}" "{script}" serve'
    return [
        "sc.exe", "config", WINDOWS_SERVICE_NAME,
        "binPath=", binpath,
        "start=", "auto",
        "DisplayName=", WINDOWS_SERVICE_DISPLAY,
    ]


def service_plan(
    action: str = "install",
    system_name: str | None = None,
    home: Path | None = None,
    command: list[str] | None = None,
    winservice: bool = False,
) -> dict[str, Any]:
    """Build (but do not apply) an install/uninstall plan for the current OS."""
    if action not in {"install", "uninstall"}:
        raise ValueError(f"unknown service action {action!r}")
    system_name = system_name or platform.system()
    home = home or Path.home()
    command = list(command or gateway_command())
    files: list[dict[str, str]] = []
    commands: list[list[str]] = []
    mechanism = ""
    fallback: str | None = None

    if system_name == "Linux":
        mechanism = "systemd --user unit"
        unit_path = home / ".config/systemd/user" / f"{SERVICE_NAME}.service"
        if action == "install":
            files.append({"path": str(unit_path), "content": render_systemd_user_unit(command)})
            commands = [
                ["systemctl", "--user", "daemon-reload"],
                ["systemctl", "--user", "enable", "--now", f"{SERVICE_NAME}.service"],
            ]
        else:
            commands = [
                ["systemctl", "--user", "disable", "--now", f"{SERVICE_NAME}.service"],
                ["systemctl", "--user", "daemon-reload"],
            ]
            files.append({"path": str(unit_path), "content": "", "remove": True})
    elif system_name == "Darwin":
        mechanism = "launchd LaunchAgent (KeepAlive)"
        plist_path = home / "Library/LaunchAgents" / f"{AUTOSTART_LABEL}.plist"
        uid = os.getuid() if hasattr(os, "getuid") else 0
        if action == "install":
            files.append({"path": str(plist_path), "content": render_launchd_plist(command, keep_alive=True)})
            commands = [["launchctl", "bootstrap", f"gui/{uid}", str(plist_path)]]
        else:
            commands = [["launchctl", "bootout", f"gui/{uid}/{AUTOSTART_LABEL}"]]
            files.append({"path": str(plist_path), "content": "", "remove": True})
    elif system_name == "Windows":
        if winservice:
            mechanism = "Windows Service (sc.exe; elevation required)"
            commands = windows_service_sc_argv(action)
        else:
            mechanism = "per-user logon startup (Scheduled Task, HKCU Run fallback)"
            launcher = windows_launcher_path()
            fallback = "autostart"
            if action == "install":
                files.append({"path": str(launcher), "content": render_windows_launcher(command)})
                commands = [windows_schtasks_argv(command, action="create", launcher_path=launcher)]
            else:
                commands = [windows_schtasks_argv(command, action="delete")]
                files.append({"path": str(launcher), "content": "", "remove": True})
    else:
        return {"available": False, "action": action, "reason": f"unsupported platform {system_name!r}"}

    return {
        "available": True,
        "action": action,
        "system": system_name,
        "mechanism": mechanism,
        "command": command,
        "files": files,
        "commands": commands,
        "task_name": TASK_NAME,
        "service_name": SERVICE_NAME,
        "fallback": fallback,
        "winservice": bool(winservice),
        "requires_elevation": bool(winservice and system_name == "Windows"),
    }


def service_status(
    system_name: str | None = None,
    home: Path | None = None,
    runner: Callable[..., Any] = subprocess.run,
) -> dict[str, Any]:
    system_name = system_name or platform.system()
    home = home or Path.home()
    if system_name == "Linux":
        unit = home / ".config/systemd/user" / f"{SERVICE_NAME}.service"
        return {
            "available": True,
            "system": system_name,
            "mechanism": "systemd --user unit",
            "installed": unit.exists(),
            "path": str(unit),
        }
    if system_name == "Darwin":
        plist = home / "Library/LaunchAgents" / f"{AUTOSTART_LABEL}.plist"
        return {
            "available": True,
            "system": system_name,
            "mechanism": "launchd LaunchAgent (KeepAlive)",
            "installed": plist.exists(),
            "path": str(plist),
        }
    if system_name == "Windows":
        try:
            result = runner(
                ["schtasks", "/query", "/tn", TASK_NAME],
                capture_output=True, text=True, timeout=15, check=False,
            )
            task_installed = result.returncode == 0
        except Exception:  # noqa: BLE001
            task_installed = False
        autostart = autostart_get(system_name="Windows")
        winservice_installed = False
        winservice_state: str | None = None
        try:
            sc_result = runner(
                ["sc.exe", "query", WINDOWS_SERVICE_NAME],
                capture_output=True, text=True, timeout=15, check=False,
            )
            if sc_result.returncode == 0:
                winservice_installed = True
                out = (getattr(sc_result, "stdout", "") or "").upper()
                for token in ("RUNNING", "STOPPED", "START_PENDING", "STOP_PENDING", "PAUSED"):
                    if token in out:
                        winservice_state = token
                        break
        except Exception:  # noqa: BLE001
            pass
        return {
            "available": True,
            "system": system_name,
            "mechanism": "per-user logon startup (Scheduled Task, HKCU Run fallback); Windows Service available via --winservice",
            "installed": bool(task_installed or autostart.get("installed") or winservice_installed),
            "task_installed": task_installed,
            "autostart_installed": bool(autostart.get("installed")),
            "winservice_installed": winservice_installed,
            "winservice_state": winservice_state,
            "winservice_name": WINDOWS_SERVICE_NAME,
            "task_name": TASK_NAME,
        }
    return {"available": False, "system": system_name, "reason": f"unsupported platform {system_name!r}"}


def service_apply(
    plan: dict[str, Any],
    runner: Callable[..., Any] = subprocess.run,
) -> dict[str, Any]:
    """Apply a plan from `service_plan`: write/remove files, then run commands."""
    if not plan.get("available"):
        return {"ok": False, "reason": plan.get("reason", "plan unavailable")}
    written: list[str] = []
    removed: list[str] = []
    results: list[dict[str, Any]] = []
    ok = True
    for file_spec in plan.get("files", []):
        path = Path(file_spec["path"])
        try:
            if file_spec.get("remove"):
                if path.exists():
                    path.unlink()
                    removed.append(str(path))
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(file_spec["content"], encoding="utf-8")
                written.append(str(path))
        except OSError as exc:
            ok = False
            results.append({"file": str(path), "ok": False, "error": str(exc)})
    for argv in plan.get("commands", []):
        try:
            result = runner(argv, capture_output=True, text=True, timeout=60, check=False)
            entry = {
                "argv": argv,
                "returncode": result.returncode,
                "stdout": (getattr(result, "stdout", "") or "")[:500],
                "stderr": (getattr(result, "stderr", "") or "")[:500],
            }
            # Tolerate benign sc.exe uninstall races: stop on an already
            # stopped service (1062) / delete of a missing service (1060).
            tolerated = (
                bool(plan.get("winservice"))
                and plan.get("action") == "uninstall"
                and len(argv) > 1
                and str(argv[0]).lower() == "sc.exe"
                and argv[1] in ("stop", "delete")
                and result.returncode in (1060, 1062)
            )
            if tolerated:
                entry["tolerated"] = True
            elif result.returncode != 0:
                ok = False
            results.append(entry)
        except Exception as exc:  # noqa: BLE001
            ok = False
            results.append({"argv": argv, "ok": False, "error": str(exc)})

    if (
        not ok
        and plan.get("winservice")
        and plan.get("action") == "install"
        and any(
            isinstance(e, dict)
            and len(e.get("argv") or []) > 1
            and e["argv"][1] == "create"
            and e.get("returncode") == 1073
            for e in results
        )
    ):
        # Service already exists (1073): update its config in place, then start.
        cfg_argv = windows_service_sc_config_argv()
        try:
            cfg = runner(cfg_argv, capture_output=True, text=True, timeout=60, check=False)
            results.append({
                "argv": cfg_argv,
                "returncode": cfg.returncode,
                "stdout": (getattr(cfg, "stdout", "") or "")[:500],
                "stderr": (getattr(cfg, "stderr", "") or "")[:500],
                "update": True,
            })
            if cfg.returncode == 0:
                start_argv = ["sc.exe", "start", WINDOWS_SERVICE_NAME]
                started = runner(start_argv, capture_output=True, text=True, timeout=60, check=False)
                results.append({
                    "argv": start_argv,
                    "returncode": started.returncode,
                    "stdout": (getattr(started, "stdout", "") or "")[:500],
                    "stderr": (getattr(started, "stderr", "") or "")[:500],
                })
                if started.returncode == 0:
                    ok = all(
                        e.get("returncode", 0) in (0, 1073)
                        for e in results
                        if isinstance(e, dict) and "returncode" in e
                    )
        except Exception as exc:  # noqa: BLE001
            results.append({"argv": cfg_argv, "ok": False, "error": str(exc)})

    if not ok and plan.get("fallback") == "autostart":
        # e.g. schtasks denied for a non-elevated token: the per-user HKCU Run
        # entry achieves the same logon-start outcome without elevation.
        action = plan.get("action")
        try:
            if action == "install":
                fb = autostart_set(plan.get("command"))
                fb_ok = bool(fb.get("available") and fb.get("installed"))
            else:
                fb = autostart_remove()
                fb_ok = bool(fb.get("available") and not fb.get("installed"))
        except Exception as exc:  # noqa: BLE001
            fb = {"available": False, "reason": str(exc)}
            fb_ok = False
        results.append({"fallback": "autostart", "result": fb})
        if fb_ok:
            ok = True
    return {
        "ok": ok,
        "action": plan.get("action"),
        "mechanism": plan.get("mechanism"),
        "files_written": written,
        "files_removed": removed,
        "results": results,
    }


# ── file operations (user level) ────────────────────────────────────────────

_SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv"}


_PS_ENV_RE = re.compile(r"\$env:([A-Za-z_][A-Za-z0-9_]*)", re.IGNORECASE)


def _normalize_path_input(value: str) -> Path:
    raw = str(value or "").strip()
    raw = _PS_ENV_RE.sub(lambda m: os.environ.get(m.group(1), m.group(0)), raw)
    raw = os.path.expandvars(raw)
    if os.name != "nt" and ("\\" in raw):
        raw = raw.replace("\\", "/")
    if len(raw) == 2 and raw[0].isalpha() and raw[1] == ":":
        raw += "\\"
    return Path(raw).expanduser()


def _roots(home: Path | None = None) -> list[Path]:
    return [REPO_ROOT.resolve(), (home or Path.home()).resolve()]


def _resolve_within(
    value: str,
    home: Path | None = None,
    *,
    full_pc_access: bool = False,
) -> Optional[Path]:
    """Resolve a user-supplied path (confined to repo/home unless `full_pc_access=True`)."""
    if not value:
        return None
    path = _normalize_path_input(str(value))
    if not path.is_absolute():
        parts = path.parts
        first = parts[0].lower() if parts else ""
        if first in USER_FOLDERS and first != "home":
            home_path = (home or Path.home()).resolve()
            rel_name = USER_FOLDERS[first]
            cand = home_path / rel_name
            onedrive_cand = home_path / "OneDrive" / rel_name
            if not cand.exists() and onedrive_cand.is_dir():
                base = onedrive_cand
            else:
                base = cand
            path = base.joinpath(*parts[1:]) if len(parts) > 1 else base
        else:
            path = REPO_ROOT / path
    try:
        resolved = path.resolve()
    except OSError:
        resolved = Path(os.path.abspath(str(path)))
    if full_pc_access:
        return resolved
    for root in _roots(home):
        if resolved == root or root in resolved.parents:
            return resolved
    return None


def _path_info(path: Path) -> dict[str, Any]:
    try:
        stat = path.stat()
        return {
            "name": path.name,
            "path": str(path),
            "is_dir": path.is_dir(),
            "size": stat.st_size if path.is_file() else None,
            "modified": _iso(stat.st_mtime),
        }
    except OSError as exc:
        return {"name": path.name, "path": str(path), "error": str(exc)}


def copy_path(
    src: str,
    dst: str,
    *,
    overwrite: bool = False,
    home: Path | None = None,
    full_pc_access: bool = False,
) -> dict[str, Any]:
    import shutil as _shutil

    source = _resolve_within(src, home, full_pc_access=full_pc_access)
    target = _resolve_within(dst, home, full_pc_access=full_pc_access)
    if source is None or target is None:
        return {"available": False, "ok": False, "reason": "source and destination must be inside the repo or user home"}
    if not source.exists():
        return {"available": False, "ok": False, "reason": f"source does not exist: {source}"}
    if source == target:
        return {"available": False, "ok": False, "reason": "source and destination are the same path"}
    roots = _roots(home)
    if source.parent == source or target.parent == target or (not full_pc_access and (source in roots or target in roots)):
        return {"available": False, "ok": False, "reason": "refusing to copy the repo root or home directory itself"}
    if source.is_dir() and source in target.parents:
        return {"available": False, "ok": False, "reason": "destination is inside the source directory"}
    if target.is_dir() and target in source.parents:
        return {"available": False, "ok": False, "reason": "destination contains the source (overwrite would delete it)"}
    if target.exists():
        if not overwrite:
            return {"available": False, "ok": False, "reason": f"destination exists: {target} (set overwrite=true to replace)"}
        if target.is_dir() and not target.is_symlink():
            _shutil.rmtree(target)
        else:
            target.unlink()
    try:
        if source.is_dir():
            _shutil.copytree(source, target)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            _shutil.copy2(source, target)
    except OSError as exc:
        return {"available": False, "ok": False, "reason": str(exc)}
    return {"available": True, "ok": True, "source": _path_info(source), "destination": _path_info(target)}


def move_path(
    src: str,
    dst: str,
    *,
    overwrite: bool = False,
    home: Path | None = None,
    full_pc_access: bool = False,
) -> dict[str, Any]:
    import shutil as _shutil

    source = _resolve_within(src, home, full_pc_access=full_pc_access)
    target = _resolve_within(dst, home, full_pc_access=full_pc_access)
    if source is None or target is None:
        return {"available": False, "ok": False, "reason": "source and destination must be inside the repo or user home"}
    if not source.exists():
        return {"available": False, "ok": False, "reason": f"source does not exist: {source}"}
    if source == target:
        return {"available": False, "ok": False, "reason": "source and destination are the same path"}
    roots = _roots(home)
    if source.parent == source or target.parent == target or (not full_pc_access and (source in roots or target in roots)):
        return {"available": False, "ok": False, "reason": "refusing to move the repo root or home directory itself"}
    if source.is_dir() and source in target.parents:
        return {"available": False, "ok": False, "reason": "destination is inside the source directory"}
    if target.is_dir() and target in source.parents:
        return {"available": False, "ok": False, "reason": "destination contains the source (overwrite would delete it)"}
    if target.exists():
        if not overwrite:
            return {"available": False, "ok": False, "reason": f"destination exists: {target} (set overwrite=true to replace)"}
        if target.is_dir() and not target.is_symlink():
            _shutil.rmtree(target)
        else:
            target.unlink()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        _shutil.move(str(source), str(target))
    except OSError as exc:
        return {"available": False, "ok": False, "reason": str(exc)}
    return {"available": True, "ok": True, "destination": _path_info(target)}


def mkdir_path(
    path: str,
    *,
    parents: bool = True,
    exist_ok: bool = True,
    home: Path | None = None,
    full_pc_access: bool = False,
) -> dict[str, Any]:
    target = _resolve_within(path, home, full_pc_access=full_pc_access)
    if target is None:
        return {"available": False, "ok": False, "reason": "path must be inside the repo or user home"}
    try:
        target.mkdir(parents=parents, exist_ok=exist_ok)
    except OSError as exc:
        return {"available": False, "ok": False, "reason": str(exc)}
    return {"available": True, "ok": True, "directory": _path_info(target)}


def trash_path(
    path: str,
    *,
    home: Path | None = None,
    trash_fn: Callable[[str], Any] | None = None,
    full_pc_access: bool = False,
) -> dict[str, Any]:
    """Move a path to the OS trash/recycle bin. Permanent delete is deliberately absent."""
    target = _resolve_within(path, home, full_pc_access=full_pc_access)
    if target is None:
        return {"available": False, "ok": False, "reason": "path must be inside the repo or user home"}
    if not target.exists():
        return {"available": False, "ok": False, "reason": f"path does not exist: {target}"}
    if target.parent == target or target in _roots(home):
        return {"available": False, "ok": False, "reason": "refusing to trash a drive root, repo root, or home directory"}
    if trash_fn is None:
        try:
            import send2trash

            trash_fn = send2trash.send2trash
        except ImportError:
            return {"available": False, "ok": False, "reason": "send2trash is not installed"}
    try:
        trash_fn(str(target))
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "ok": False, "reason": str(exc)}
    return {"available": True, "ok": True, "trashed": str(target), "still_exists": target.exists()}


def _resolve_readable_file(
    value: str,
    home: Path | None = None,
    *,
    full_pc_access: bool = False,
) -> Optional[Path]:
    """Resolve an existing file (across repo/home, Desktop/OneDrive Desktop, or any drive when full_pc_access=True)."""
    raw = str(value or "").strip()
    if not raw:
        return None
    direct = _resolve_within(raw, home, full_pc_access=full_pc_access)
    if direct is not None and direct.is_file():
        return direct
    p = _normalize_path_input(raw)
    if not p.is_absolute():
        home_path = (home or Path.home()).resolve()
        for base in (home_path, home_path / "OneDrive", home_path / "Desktop", home_path / "OneDrive" / "Desktop"):
            cand = (base / p).resolve()
            if (full_pc_access or cand == home_path or home_path in cand.parents) and cand.is_file():
                return cand
    return None


def _is_sensitive_path(path: Path) -> bool:
    name = path.name.lower()
    parts = {part.lower() for part in path.parts}
    if ".git" in parts or ".ssh" in parts or ("whatsapp" in parts and "auth" in parts):
        return True
    if name in {".env", ".env.local", "id_rsa", "id_ed25519"} or name.endswith((".pem", ".key", ".p12", ".pfx")):
        return True
    return False


def read_text_file(
    path: str,
    *,
    max_bytes: int = 32768,
    home: Path | None = None,
    full_pc_access: bool = False,
) -> dict[str, Any]:
    """Read bounded UTF-8/text content from a file."""
    resolved = _resolve_readable_file(path, home, full_pc_access=full_pc_access)
    if resolved is None:
        return {"available": False, "ok": False, "reason": f"file not found or outside allowed roots: {path}"}
    if not full_pc_access and _is_sensitive_path(resolved):
        return {"available": False, "ok": False, "reason": f"refusing to read sensitive path: {resolved.name}"}
    cap = 2 * 1024 * 1024 if full_pc_access else 262144
    limit = max(256, min(int(max_bytes or 32768), cap))
    try:
        raw = resolved.read_bytes()
    except OSError as exc:
        return {"available": False, "ok": False, "reason": str(exc), "path": str(resolved)}
    truncated = len(raw) > limit
    text = raw[:limit].decode("utf-8", errors="replace")
    return {
        "available": True,
        "ok": True,
        "path": str(resolved),
        "name": resolved.name,
        "size": len(raw),
        "truncated": truncated,
        "content": text,
    }


def write_text_file(
    path: str,
    content: str,
    *,
    append: bool = False,
    overwrite: bool = True,
    encoding: str = "utf-8",
    create_dirs: bool = True,
    home: Path | None = None,
    full_pc_access: bool = False,
) -> dict[str, Any]:
    """Write or append UTF-8 text to a file."""
    raw_path = str(path or "").strip()
    target = _resolve_within(raw_path, home, full_pc_access=full_pc_access)
    if target is None:
        return {"available": False, "ok": False, "reason": "path must be inside the repo or user home"}
    if target.parent == target or (not full_pc_access and target in _roots(home)):
        return {"available": False, "ok": False, "reason": "refusing to write directly to drive root, repo root, or home directory"}
    if not full_pc_access and _is_sensitive_path(target):
        return {"available": False, "ok": False, "reason": f"refusing to write sensitive path: {target.name}"}
    if target.is_symlink():
        return {"available": False, "ok": False, "reason": "refusing to write through a symbolic link"}
    if target.exists() and target.is_dir():
        return {"available": False, "ok": False, "reason": f"path is a directory: {target}"}
    if target.exists() and not append and not overwrite:
        return {"available": False, "ok": False, "reason": f"destination exists: {target} (set overwrite=true or append=true)"}
    text = str(content if content is not None else "")
    if not text:
        return {
            "available": False,
            "ok": False,
            "reason": "content must not be empty; read the requested inputs and provide the intended output text",
        }
    max_write = 32 * 1024 * 1024 if full_pc_access else 2_097_152
    if len(text) > max_write:
        return {"available": False, "ok": False, "reason": f"content exceeds {max_write // (1024 * 1024)} MiB text write limit"}
    try:
        if create_dirs:
            target.parent.mkdir(parents=True, exist_ok=True)
        elif not target.parent.is_dir():
            return {"available": False, "ok": False, "reason": f"parent directory does not exist: {target.parent}"}
        if append and target.exists():
            existing = target.read_text(encoding=encoding, errors="replace")
            target.write_text(existing + text, encoding=encoding)
        else:
            target.write_text(text, encoding=encoding)
    except (OSError, LookupError) as exc:
        return {"available": False, "ok": False, "reason": str(exc), "path": str(target)}
    return {
        "available": True,
        "ok": True,
        "appended": bool(append),
        "bytes_written": len(text.encode(encoding, errors="replace")),
        "file": _path_info(target),
        "path": str(target),
    }


def search_files(
    folder: str = "home",
    query: str = "",
    *,
    limit: int = 50,
    home: Path | None = None,
    max_depth: int = 4,
    max_dirs: int = 2000,
    max_seconds: float | None = None,
    full_pc_access: bool = False,
) -> dict[str, Any]:
    import fnmatch as _fnmatch

    raw_folder = str(folder or "home").strip()
    folder_key = raw_folder.lower()
    home_path = (home or Path.home()).resolve()
    if folder_key in USER_FOLDERS:
        primary = (home_path / USER_FOLDERS[folder_key]).resolve()
        if not (primary == home_path or home_path in primary.parents):
            return {"available": False, "reason": "folder escapes the user home directory", "files": []}
        targets = _folder_targets(folder_key, home_path)
    else:
        custom = _resolve_within(raw_folder, home_path, full_pc_access=full_pc_access)
        if custom is None or not custom.is_dir():
            return {
                "available": False,
                "reason": (
                    f"folder not found: {raw_folder!r}"
                    if full_pc_access
                    else f"unknown folder {raw_folder!r}; choices: {', '.join(sorted(USER_FOLDERS))} or valid repo/home dir"
                ),
                "files": [],
            }
        primary = custom
        targets = [custom]
    if not targets:
        return {"available": False, "reason": f"folder does not exist: {primary}", "folder": raw_folder, "files": []}
    base = targets[0]
    limit = max(1, min(int(limit or 50), 200))
    needle = (query or "").strip().lower()
    use_glob = any(ch in needle for ch in ("*", "?"))
    rows: list[dict[str, Any]] = []
    visited = 0
    seen_paths: set[str] = set()
    from collections import deque as _deque

    deadline = (time.monotonic() + float(max_seconds)) if max_seconds and max_seconds > 0 else None
    queue: _deque[tuple[Path, int]] = _deque((t, 0) for t in targets)
    while queue and visited < max_dirs and len(rows) < limit * 4:
        if deadline is not None and time.monotonic() >= deadline:
            break
        current, depth = queue.popleft()
        visited += 1
        try:
            entries = list(current.iterdir())
        except OSError:
            continue
        for entry in entries:
            try:
                key = str(entry.resolve())
            except OSError:
                key = str(entry)
            if key in seen_paths:
                continue
            seen_paths.add(key)
            if depth > max_depth:
                continue
            is_dir = entry.is_dir()
            if is_dir and entry.name not in _SKIP_DIRS:
                queue.append((entry, depth + 1))
            if needle:
                name_low = entry.name.lower()
                if not (_fnmatch.fnmatch(name_low, needle) if use_glob else (needle in name_low)):
                    continue
            try:
                stat = entry.stat()
                rows.append(
                    {
                        "name": entry.name,
                        "path": str(entry),
                        "is_dir": is_dir,
                        "size": stat.st_size if entry.is_file() else None,
                        "modified": _iso(stat.st_mtime),
                        "_mtime": stat.st_mtime,
                    }
                )
            except OSError:
                continue
    rows.sort(key=lambda r: r["_mtime"], reverse=True)
    for row in rows:
        row.pop("_mtime", None)
    return {
        "available": True,
        "folder": folder,
        "path": str(base),
        "dirs_visited": visited,
        "files": rows[:limit],
    }


def archive_create(
    src: Any,
    dst: str,
    *,
    home: Path | None = None,
    max_files: int = 10_000,
    full_pc_access: bool = False,
) -> dict[str, Any]:
    import zipfile

    raw_sources = list(src) if isinstance(src, (list, tuple)) else [src]
    sources: list[Path] = []
    for item in raw_sources:
        resolved = _resolve_within(str(item), home, full_pc_access=full_pc_access)
        if resolved is None:
            return {"available": False, "ok": False, "reason": "source and destination must be inside the repo or user home"}
        if not resolved.exists():
            return {"available": False, "ok": False, "reason": f"source does not exist: {resolved}"}
        sources.append(resolved)
    target = _resolve_within(dst, home, full_pc_access=full_pc_access)
    if not sources or target is None:
        return {"available": False, "ok": False, "reason": "source and destination must be inside the repo or user home"}
    if target.suffix.lower() != ".zip":
        target = target.with_suffix(target.suffix + ".zip")
    if target.exists():
        return {"available": False, "ok": False, "reason": f"destination exists: {target}"}
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        count = 0
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as handle:
            for source in sources:
                if source.is_file():
                    handle.write(source, arcname=source.name)
                    count += 1
                    if count >= max_files:
                        break
                else:
                    for path in sorted(source.rglob("*")):
                        if path.is_file():
                            handle.write(path, arcname=str(path.relative_to(source)))
                            count += 1
                            if count >= max_files:
                                break
                    if count >= max_files:
                        break
    except (OSError, RuntimeError) as exc:
        return {"available": False, "ok": False, "reason": str(exc)}
    return {"available": True, "ok": True, "archive": _path_info(target), "entries": count}


def archive_list(
    path: str,
    *,
    home: Path | None = None,
    limit: int = 500,
    full_pc_access: bool = False,
) -> dict[str, Any]:
    import zipfile

    target = _resolve_within(path, home, full_pc_access=full_pc_access)
    if target is None:
        return {"available": False, "reason": "path must be inside the repo or user home", "entries": []}
    if not target.is_file():
        return {"available": False, "reason": f"archive does not exist: {target}", "entries": []}
    try:
        with zipfile.ZipFile(target) as handle:
            names = handle.namelist()
    except (OSError, zipfile.BadZipFile) as exc:
        return {"available": False, "reason": str(exc), "entries": []}
    limit = max(1, min(int(limit or 500), 5000))
    return {"available": True, "archive": str(target), "count": len(names), "entries": names[:limit]}


# ── personalization: wallpaper, appearance, volume ──────────────────────────

_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}


def _win_set_wallpaper(path: Path) -> bool:
    import ctypes

    result = ctypes.windll.user32.SystemParametersInfoW(20, 0, str(path), 3)  # SPI_SETDESKWALLPAPER
    return bool(result)


def set_wallpaper(
    path: str,
    system_name: str | None = None,
    runner: Callable[..., Any] = subprocess.run,
    setter: Callable[[Path], bool] | None = None,
    home: Path | None = None,
    *,
    full_pc_access: bool = False,
) -> dict[str, Any]:
    system_name = system_name or platform.system()
    target = _resolve_within(path, home, full_pc_access=full_pc_access)
    if target is None:
        return {"available": False, "ok": False, "reason": "image must be inside the repo or user home"}
    if not target.is_file() or target.suffix.lower() not in _IMAGE_SUFFIXES:
        return {"available": False, "ok": False, "reason": f"not an image file: {target}"}
    try:
        if system_name == "Windows":
            ok = bool((setter or _win_set_wallpaper)(target))
            return {"available": True, "ok": ok, "path": str(target), "mechanism": "SystemParametersInfoW"}
        if system_name == "Darwin":
            script = f'tell application "Finder" to set desktop picture to POSIX file "{target}"'
            result = runner(["osascript", "-e", script], capture_output=True, text=True, timeout=20, check=False)
            return {"available": True, "ok": result.returncode == 0, "path": str(target), "mechanism": "osascript Finder"}
        if shutil.which("gsettings"):
            uri = target.as_uri()
            result = runner(
                ["gsettings", "set", "org.gnome.desktop.background", "picture-uri", uri],
                capture_output=True, text=True, timeout=20, check=False,
            )
            return {"available": True, "ok": result.returncode == 0, "path": str(target), "mechanism": "gsettings"}
        return {"available": False, "ok": False, "reason": "gsettings is not installed"}
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "ok": False, "reason": str(exc)}


def _parse_bool_text(text: str) -> Optional[bool]:
    value = (text or "").strip().lower()
    if value in {"true", "1", "yes"}:
        return True
    if value in {"false", "0", "no"}:
        return False
    return None


def _win_read_personalize(reg_reader: Callable[[str], Any] | None) -> Any:
    if reg_reader is not None:
        return reg_reader("AppsUseLightTheme")
    import winreg

    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Personalize")
    except FileNotFoundError:
        return None
    try:
        try:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
        except FileNotFoundError:
            return None
        return value
    finally:
        winreg.CloseKey(key)


def get_appearance(
    system_name: str | None = None,
    runner: Callable[..., Any] = subprocess.run,
    reg_reader: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    system_name = system_name or platform.system()
    try:
        if system_name == "Windows":
            value = _win_read_personalize(reg_reader)
            if value is None:
                return {"available": True, "mode": "unknown", "source": "HKCU Personalize AppsUseLightTheme (unset; Windows default is light)"}
            return {"available": True, "mode": "light" if int(value) == 1 else "dark", "source": "HKCU Personalize AppsUseLightTheme"}
        if system_name == "Darwin":
            result = runner(
                ["osascript", "-e", 'tell application "System Events" to tell appearance preferences to get dark mode'],
                capture_output=True, text=True, timeout=15, check=False,
            )
            dark = _parse_bool_text(result.stdout or "")
            mode = "unknown" if dark is None else ("dark" if dark else "light")
            return {"available": result.returncode == 0, "mode": mode, "source": "osascript dark mode"}
        if shutil.which("gsettings"):
            result = runner(
                ["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"],
                capture_output=True, text=True, timeout=15, check=False,
            )
            text = (result.stdout or "").lower()
            mode = "dark" if "prefer-dark" in text else ("light" if "prefer-light" in text else "unknown")
            return {"available": result.returncode == 0, "mode": mode, "source": "gsettings color-scheme"}
        return {"available": False, "mode": "unknown", "reason": "gsettings is not installed"}
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "mode": "unknown", "reason": str(exc)}


def _win_write_personalize(value: int, reg_writer: Callable[[int], Any] | None) -> None:
    if reg_writer is not None:
        reg_writer(value)
        return
    import winreg

    key = winreg.OpenKey(
        winreg.HKEY_CURRENT_USER,
        r"Software\Microsoft\Windows\CurrentVersion\Personalize",
        0,
        winreg.KEY_SET_VALUE,
    )
    try:
        winreg.SetValueEx(key, "AppsUseLightTheme", 0, winreg.REG_DWORD, int(value))
    finally:
        winreg.CloseKey(key)


def set_appearance(
    mode: str,
    system_name: str | None = None,
    runner: Callable[..., Any] = subprocess.run,
    reg_writer: Callable[[int], Any] | None = None,
) -> dict[str, Any]:
    mode = (mode or "").lower()
    if mode not in {"dark", "light"}:
        return {"available": False, "ok": False, "reason": "mode must be 'dark' or 'light'"}
    system_name = system_name or platform.system()
    try:
        if system_name == "Windows":
            _win_write_personalize(0 if mode == "dark" else 1, reg_writer)
            return {"available": True, "ok": True, "mode": mode, "mechanism": "HKCU Personalize AppsUseLightTheme"}
        if system_name == "Darwin":
            script = f'tell application "System Events" to tell appearance preferences to set dark mode {"true" if mode == "dark" else "false"}'
            result = runner(["osascript", "-e", script], capture_output=True, text=True, timeout=20, check=False)
            return {"available": True, "ok": result.returncode == 0, "mode": mode, "mechanism": "osascript dark mode"}
        if shutil.which("gsettings"):
            scheme = "prefer-dark" if mode == "dark" else "prefer-light"
            result = runner(
                ["gsettings", "set", "org.gnome.desktop.interface", "color-scheme", scheme],
                capture_output=True, text=True, timeout=20, check=False,
            )
            return {"available": True, "ok": result.returncode == 0, "mode": mode, "mechanism": "gsettings color-scheme"}
        return {"available": False, "ok": False, "reason": "gsettings is not installed"}
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "ok": False, "reason": str(exc)}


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


def _win_key_press(keycode: int) -> None:
    import win32api

    win32api.keybd_event(keycode, 0, 0, 0)
    win32api.keybd_event(keycode, 0, 2, 0)  # KEYEVENTF_KEYUP


def get_volume(
    system_name: str | None = None,
    runner: Callable[..., Any] = subprocess.run,
    pycaw_module: Any = None,
) -> dict[str, Any]:
    system_name = system_name or platform.system()
    try:
        if system_name == "Windows":
            via_pycaw = _win_volume("get", pycaw_module=pycaw_module)
            if via_pycaw is not None:
                return {"available": True, **via_pycaw}
            return {
                "available": False,
                "reason": "no activatable CoreAudio endpoint in this session via pycaw (install pycaw from requirements/core.txt if missing); media-key set still works",
            }
        if system_name == "Darwin":
            result = runner(
                ["osascript", "-e", "get volume settings"],
                capture_output=True, text=True, timeout=15, check=False,
            )
            if result.returncode != 0:
                return {"available": False, "reason": f"osascript exited {result.returncode}"}
            return _parse_osx_volume_settings(result.stdout or "")
        if shutil.which("pactl"):
            result = runner(
                ["pactl", "get-sink-volume", "@DEFAULT_SINK@"],
                capture_output=True, text=True, timeout=15, check=False,
            )
            percent = _parse_percent(result.stdout or "")
            muted_result = runner(
                ["pactl", "get-sink-mute", "@DEFAULT_SINK@"],
                capture_output=True, text=True, timeout=15, check=False,
            )
            muted = "yes" in (muted_result.stdout or "").lower()
            return {"available": result.returncode == 0, "percent": percent, "muted": muted, "source": "pactl"}
        return {"available": False, "reason": "pactl is not installed"}
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": str(exc)}


def set_volume(
    action: str,
    level: Optional[int] = None,
    system_name: str | None = None,
    runner: Callable[..., Any] = subprocess.run,
    key_fn: Callable[[int], Any] | None = None,
    pycaw_module: Any = None,
) -> dict[str, Any]:
    action = (action or "").lower()
    if action not in {"up", "down", "mute", "unmute", "set"}:
        return {"available": False, "ok": False, "reason": "action must be up, down, mute, unmute or set"}
    if action == "set" and (level is None or not (0 <= int(level) <= 100)):
        return {"available": False, "ok": False, "reason": "set requires level 0..100"}
    system_name = system_name or platform.system()
    try:
        if system_name == "Windows":
            via_pycaw = _win_volume(action, level=int(level) if level is not None else None, pycaw_module=pycaw_module)
            if via_pycaw is not None:
                return {"available": True, "ok": True, "action": action, **via_pycaw}
            if action == "set":
                return {
                    "available": False,
                    "ok": False,
                    "reason": "absolute volume set needs an activatable CoreAudio endpoint via pycaw, unavailable in this session; use up/down (each press is a step)",
                }
            codes = {"up": 0xAF, "down": 0xAE, "mute": 0xAD, "unmute": 0xAD}  # VK_VOLUME_*
            press = key_fn or _win_key_press
            press(codes[action])
            return {
                "available": True,
                "ok": True,
                "action": action,
                "mechanism": "VK_VOLUME_* media key",
                "note": "mute/unmute both toggle on Windows" if action in {"mute", "unmute"} else None,
            }
        if system_name == "Darwin":
            if action == "set":
                argv = ["osascript", "-e", f"set volume output volume {int(level)}"]
            elif action == "mute":
                argv = ["osascript", "-e", "set volume output muted true"]
            elif action == "unmute":
                argv = ["osascript", "-e", "set volume output muted false"]
            elif action == "up":
                argv = ["osascript", "-e", "set volume output volume (output volume of (get volume settings) + 6)"]
            else:
                argv = ["osascript", "-e", "set volume output volume (output volume of (get volume settings) - 6)"]
            result = runner(argv, capture_output=True, text=True, timeout=15, check=False)
            return {"available": True, "ok": result.returncode == 0, "action": action, "mechanism": "osascript"}
        if shutil.which("pactl"):
            if action == "set":
                argv = ["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{int(level)}%"]
            elif action == "mute":
                argv = ["pactl", "set-sink-mute", "@DEFAULT_SINK@", "1"]
            elif action == "unmute":
                argv = ["pactl", "set-sink-mute", "@DEFAULT_SINK@", "0"]
            elif action == "up":
                argv = ["pactl", "set-sink-volume", "@DEFAULT_SINK@", "+5%"]
            else:
                argv = ["pactl", "set-sink-volume", "@DEFAULT_SINK@", "-5%"]
            result = runner(argv, capture_output=True, text=True, timeout=15, check=False)
            return {"available": True, "ok": result.returncode == 0, "action": action, "mechanism": "pactl"}
        return {"available": False, "ok": False, "reason": "pactl is not installed"}
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "ok": False, "reason": str(exc)}


# ── inventory: wifi, power scheme, startup items, services, users ───────────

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


def wifi_info(
    system_name: str | None = None,
    runner: Callable[..., Any] = subprocess.run,
) -> dict[str, Any]:
    system_name = system_name or platform.system()
    try:
        if system_name == "Windows":
            result = runner(["netsh", "wlan", "show", "interfaces"], capture_output=True, text=True, timeout=20, check=False)
            if result.returncode != 0:
                return {"available": False, "reason": f"netsh exited {result.returncode}: {(result.stderr or '').strip()[:200]}"}
            parsed = _parse_netsh_wlan(result.stdout or "")
            if parsed is None:
                return {"available": False, "reason": "no wireless interface reported by netsh"}
            return {"available": True, "source": "netsh wlan", **parsed}
        if system_name == "Darwin":
            result = runner(["networksetup", "-getairportnetwork", "en0"], capture_output=True, text=True, timeout=15, check=False)
            text = (result.stdout or "").strip()
            ssid = text.split(":", 1)[-1].strip() if ":" in text else None
            if result.returncode != 0 or not ssid or ssid.lower().startswith("not associated"):
                return {"available": False, "reason": text[:200] or f"networksetup exited {result.returncode}"}
            return {"available": True, "source": "networksetup", "ssid": ssid, "state": "connected", "signal_percent": None}
        if shutil.which("nmcli"):
            result = runner(
                ["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL,CHAN", "device", "wifi", "list"],
                capture_output=True, text=True, timeout=20, check=False,
            )
            for line in (result.stdout or "").splitlines():
                if line.startswith("yes:"):
                    parts = line.split(":")
                    ssid = ":".join(parts[1:-2]) if len(parts) > 4 else (parts[1] if len(parts) > 1 else "")
                    return {
                        "available": True, "source": "nmcli", "state": "connected",
                        "ssid": ssid, "signal_percent": int(parts[-2]) if parts[-2].isdigit() else None,
                        "channel": parts[-1] if parts else None,
                    }
            return {"available": False, "reason": "no active Wi-Fi connection (nmcli)"}
        return {"available": False, "reason": "nmcli is not installed"}
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": str(exc)}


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


def power_scheme_info(
    system_name: str | None = None,
    runner: Callable[..., Any] = subprocess.run,
    sysfs_root: Path | None = None,
) -> dict[str, Any]:
    system_name = system_name or platform.system()
    try:
        if system_name == "Windows":
            result = runner(["powercfg", "/getactivescheme"], capture_output=True, text=True, timeout=15, check=False)
            parsed = _parse_powercfg_scheme(result.stdout or "")
            if parsed is None:
                return {"available": False, "reason": f"powercfg exited {result.returncode} without a scheme"}
            return {"available": True, "source": "powercfg", **parsed}
        if system_name == "Darwin":
            result = runner(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=15, check=False)
            parsed = _parse_pmset_battery(result.stdout or "")
            if parsed is None:
                return {"available": False, "reason": "pmset reported no battery"}
            return {"available": True, **parsed}
        root = sysfs_root or Path("/sys")
        states_path = root / "power" / "state"
        if states_path.exists():
            states = states_path.read_text(encoding="utf-8", errors="replace").split()
            supply = root / "class" / "power_supply"
            batteries = []
            if supply.is_dir():
                for entry in sorted(supply.iterdir()):
                    cap = entry / "capacity"
                    if entry.name.startswith("BAT") and cap.exists():
                        try:
                            batteries.append({"name": entry.name, "percent": int(cap.read_text().strip())})
                        except (OSError, ValueError):
                            pass
            return {"available": True, "source": "sysfs", "sleep_states": states, "batteries": batteries}
        return {"available": False, "reason": "no /sys power information on this platform"}
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": str(exc)}


def _parse_run_entries(entries: dict[str, str], source: str) -> list[dict[str, str]]:
    return [
        {"name": name, "command": command, "source": source}
        for name, command in sorted(entries.items())
        if name and command
    ]


def _read_run_key(winreg_module: Any, hive: Any, label: str) -> list[dict[str, str]]:
    entries: dict[str, str] = {}
    try:
        key = winreg_module.OpenKey(hive, r"Software\Microsoft\Windows\CurrentVersion\Run")
    except OSError:
        return []
    try:
        index = 0
        while True:
            try:
                name, value, _kind = winreg_module.EnumValue(key, index)
            except OSError:
                break
            entries[str(name)] = str(value)
            index += 1
    finally:
        winreg_module.CloseKey(key)
    return _parse_run_entries(entries, label)


def defender_status(
    system_name: str | None = None,
    runner: Callable[..., Any] = subprocess.run,
) -> dict[str, Any]:
    """Read Windows Defender real-time protection status without changing it."""
    system_name = system_name or platform.system()
    if system_name != "Windows":
        return {"available": False, "reason": f"not applicable on {system_name}", "status": "unknown"}
    command = (
        "try { Get-MpComputerStatus -ErrorAction Stop "
        "| Select-Object RealTimeProtectionEnabled,AntivirusEnabled,AntispywareEnabled,"
        "NISEnabled,IoavProtectionEnabled,AntivirusSignatureLastUpdated "
        "| ConvertTo-Json -Compress } catch { "
        "$e = $_.Exception.Message; [Console]::Error.WriteLine($e); exit 1 }"
    )
    try:
        result = runner(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        stdout = str(result.stdout or "").strip()
        stderr = str(result.stderr or "").strip()
        combined = f"{stdout}\n{stderr}".lower()
        if int(result.returncode or 0) != 0:
            return {"available": False, "reason": stderr or stdout or "PowerShell command failed", "status": "unknown"}
        if "invalid class" in combined or "get-mpcomputerstatus" in combined and "cannot find" in combined:
            return {"available": False, "reason": stderr or stdout or "Defender status unavailable", "status": "unknown"}
        if not stdout:
            return {"available": False, "reason": "PowerShell returned no Defender status", "status": "unknown"}
        data = json.loads(stdout)
        if not isinstance(data, dict):
            return {"available": False, "reason": "unexpected Defender status payload", "status": "unknown"}
        return {
            "available": True,
            "source": "Get-MpComputerStatus",
            "real_time_protection": bool(data.get("RealTimeProtectionEnabled")),
            "antivirus_enabled": data.get("AntivirusEnabled"),
            "antispyware_enabled": data.get("AntispywareEnabled"),
            "network_inspection_enabled": data.get("NISEnabled"),
            "ioav_protection_enabled": data.get("IoavProtectionEnabled"),
            "signature_last_updated": data.get("AntivirusSignatureLastUpdated"),
            "status": "protected" if data.get("RealTimeProtectionEnabled") else "disabled",
        }
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": str(exc), "status": "unknown"}


def startup_items(
    system_name: str | None = None,
    home: Path | None = None,
    winreg_module: Any = None,
    startup_dirs: list[Path] | None = None,
) -> dict[str, Any]:
    system_name = system_name or platform.system()
    home = home or Path.home()
    items: list[dict[str, str]] = []
    sources: list[str] = []
    try:
        if system_name == "Windows":
            if winreg_module is None:
                import winreg as winreg_module  # type: ignore[no-redef]
            items += _read_run_key(winreg_module, winreg_module.HKEY_CURRENT_USER, "HKCU Run")
            sources.append("HKCU Run")
            items += _read_run_key(winreg_module, winreg_module.HKEY_LOCAL_MACHINE, "HKLM Run")
            sources.append("HKLM Run")
            if startup_dirs is None:
                startup_dirs = [
                    home / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
                ]
                programdata = os.environ.get("PROGRAMDATA")
                if programdata:
                    startup_dirs.append(
                        Path(programdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
                    )
            for directory in startup_dirs:
                if not directory.is_dir():
                    continue
                sources.append(str(directory))
                for path in sorted(directory.iterdir()):
                    if path.is_file() and path.name.lower() != "desktop.ini":
                        items.append({"name": path.stem, "command": str(path), "source": str(directory)})
        elif system_name == "Darwin":
            directory = home / "Library/LaunchAgents"
            sources.append(str(directory))
            if directory.is_dir():
                for path in sorted(directory.glob("*.plist")):
                    try:
                        data = plistlib.loads(path.read_bytes())
                    except Exception:  # noqa: BLE001
                        continue
                    args = data.get("ProgramArguments") or []
                    items.append(
                        {
                            "name": str(data.get("Label") or path.stem),
                            "command": " ".join(str(a) for a in args),
                            "source": str(path),
                        }
                    )
        else:
            directory = home / ".config/autostart"
            sources.append(str(directory))
            if directory.is_dir():
                for path in sorted(directory.glob("*.desktop")):
                    fields = _parse_desktop_entry(path.read_text(encoding="utf-8", errors="replace"))
                    if fields.get("Name"):
                        items.append({"name": fields["Name"], "command": fields.get("Exec", ""), "source": str(path)})
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": str(exc), "items": items, "sources": sources}
    return {"available": True, "sources": sources, "count": len(items), "items": items}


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


def services_list(
    system_name: str | None = None,
    runner: Callable[..., Any] = subprocess.run,
    limit: int = 200,
) -> dict[str, Any]:
    system_name = system_name or platform.system()
    limit = max(1, min(int(limit or 200), 1000))
    try:
        if system_name == "Windows":
            result = runner(["sc", "query", "state=", "all"], capture_output=True, text=True, timeout=60, check=False)
            if result.returncode != 0:
                return {"available": False, "reason": f"sc query exited {result.returncode}", "services": []}
            entries = _parse_sc_query(result.stdout or "", limit)
            return {"available": True, "source": "sc query", "count": len(entries), "services": entries}
        if system_name == "Darwin":
            result = runner(["launchctl", "list"], capture_output=True, text=True, timeout=30, check=False)
            if result.returncode != 0:
                return {"available": False, "reason": f"launchctl exited {result.returncode}", "services": []}
            entries = _parse_launchctl_list(result.stdout or "", limit)
            return {"available": True, "source": "launchctl list", "count": len(entries), "services": entries}
        if shutil.which("systemctl"):
            result = runner(
                ["systemctl", "list-units", "--type=service", "--all", "--no-legend", "--no-pager"],
                capture_output=True, text=True, timeout=30, check=False,
            )
            if result.returncode != 0:
                return {"available": False, "reason": f"systemctl exited {result.returncode}", "services": []}
            entries = _parse_systemctl_units(result.stdout or "", limit)
            return {"available": True, "source": "systemctl list-units", "count": len(entries), "services": entries}
        return {"available": False, "reason": "systemctl is not installed", "services": []}
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": str(exc), "services": []}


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


def users_list(
    system_name: str | None = None,
    runner: Callable[..., Any] = subprocess.run,
    net_module: Any = None,
    pwd_module: Any = None,
    limit: int = 200,
) -> dict[str, Any]:
    system_name = system_name or platform.system()
    limit = max(1, min(int(limit or 200), 1000))
    try:
        if system_name == "Windows":
            if net_module is None:
                try:
                    import win32net as net_module  # type: ignore[no-redef]
                except ImportError:
                    net_module = None
            if net_module is not None:
                users, _total, _resume = net_module.NetUserEnum(None, 0)
                entries = [{"name": str(u.get("name", ""))} for u in users]
                return {"available": True, "source": "win32net NetUserEnum", "count": len(entries), "users": entries[:limit]}
            result = runner(["net", "user"], capture_output=True, text=True, timeout=20, check=False)
            if result.returncode != 0:
                return {"available": False, "reason": f"net user exited {result.returncode}", "users": []}
            entries = _parse_net_user(result.stdout or "")
            return {"available": True, "source": "net user", "count": len(entries), "users": entries[:limit]}
        if pwd_module is None:
            import pwd as pwd_module  # type: ignore[no-redef]

        entries = []
        for record in pwd_module.getpwall():
            if record.pw_uid != 0 and record.pw_uid < 1000:
                continue
            if record.pw_name.endswith("$"):
                continue
            entries.append(
                {
                    "name": record.pw_name,
                    "uid": record.pw_uid,
                    "home": record.pw_dir,
                    "shell": record.pw_shell,
                }
            )
            if len(entries) >= limit:
                break
        return {"available": True, "source": "pwd.getpwall", "count": len(entries), "users": entries}
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": str(exc), "users": []}


# ── logs, registry, user environment ────────────────────────────────────────

def tail_log(name: str, lines: int = 50, log_dir: Path | None = None) -> dict[str, Any]:
    from .paths import LOG_DIR

    directory = Path(log_dir) if log_dir is not None else LOG_DIR
    if not directory.is_dir():
        return {"available": False, "reason": f"log directory does not exist: {directory}", "files": []}
    available_files = sorted(p.name for p in directory.iterdir() if p.is_file())
    if not name or Path(name).name != name:
        return {"available": False, "reason": "log name must be a plain file name", "files": available_files}
    target = directory / name
    if not target.is_file():
        return {"available": False, "reason": f"log not found: {name}", "files": available_files}
    wanted = max(1, min(int(lines or 50), 500))
    try:
        size = target.stat().st_size
        window = 262_144
        with target.open("rb") as handle:
            if size > window:
                handle.seek(size - window)
            raw = handle.read()
        text_lines = raw.decode("utf-8", errors="replace").splitlines()
    except OSError as exc:
        return {"available": False, "reason": str(exc), "files": available_files}
    return {
        "available": True,
        "file": name,
        "size": size,
        "lines": text_lines[-wanted:],
        "files": available_files,
    }


_SENSITIVE_MARKERS = ("password", "passwd", "secret", "token", "credential", "auth")


def registry_read(
    key_path: str,
    *,
    system_name: str | None = None,
    winreg_module: Any = None,
    max_values: int = 100,
) -> dict[str, Any]:
    system_name = system_name or platform.system()
    if winreg_module is None:
        if system_name != "Windows":
            return {"available": False, "reason": "registry is Windows-only"}
        try:
            import winreg as winreg_module  # type: ignore[no-redef]
        except ImportError:
            return {"available": False, "reason": "winreg is not available"}
    roots = {
        "HKCU": winreg_module.HKEY_CURRENT_USER,
        "HKEY_CURRENT_USER": winreg_module.HKEY_CURRENT_USER,
        "HKLM": winreg_module.HKEY_LOCAL_MACHINE,
        "HKEY_LOCAL_MACHINE": winreg_module.HKEY_LOCAL_MACHINE,
        "HKCR": winreg_module.HKEY_CLASSES_ROOT,
        "HKEY_CLASSES_ROOT": winreg_module.HKEY_CLASSES_ROOT,
        "HKU": winreg_module.HKEY_USERS,
        "HKEY_USERS": winreg_module.HKEY_USERS,
        "HKCC": winreg_module.HKEY_CURRENT_CONFIG,
        "HKEY_CURRENT_CONFIG": winreg_module.HKEY_CURRENT_CONFIG,
    }
    parts = [p for p in str(key_path or "").replace("/", "\\").split("\\") if p]
    if not parts or parts[0].upper() not in roots:
        return {"available": False, "reason": "key path must start with HKCU/HKLM/HKCR/HKU/HKCC"}
    hive = roots[parts[0].upper()]
    sub_path = "\\".join(parts[1:])
    try:
        key = winreg_module.OpenKey(hive, sub_path)
    except OSError as exc:
        return {"available": False, "reason": f"cannot open key: {exc}"}
    values: list[dict[str, Any]] = []
    try:
        index = 0
        while index < max_values:
            try:
                name, value, kind = winreg_module.EnumValue(key, index)
            except OSError:
                break
            index += 1
            value_name = str(name)
            if any(marker in value_name.lower() for marker in _SENSITIVE_MARKERS):
                values.append({"name": value_name, "value": "<skipped: sensitive name>", "type": kind})
            elif isinstance(value, bytes):
                values.append({"name": value_name, "value": f"<binary {len(value)} bytes>", "type": kind})
            elif isinstance(value, str):
                values.append({"name": value_name, "value": value[:500], "type": kind})
            else:
                values.append({"name": value_name, "value": value, "type": kind})
    finally:
        winreg_module.CloseKey(key)
    return {"available": True, "key": "\\".join(parts), "count": len(values), "values": values}


_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _broadcast_env_change() -> bool:
    import ctypes

    result = ctypes.windll.user32.SendMessageTimeoutW(
        0xFFFF, 0x001A, 0, "Environment", 0x0002, 5000, None
    )
    return bool(result)


def user_env_set(
    name: str,
    value: str = "",
    *,
    system_name: str | None = None,
    winreg_module: Any = None,
    broadcaster: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Set (or, with an empty value, unset) a per-user environment variable. Windows only."""
    system_name = system_name or platform.system()
    var_name = str(name or "").strip()
    if not _ENV_NAME_RE.match(var_name):
        return {"available": False, "ok": False, "reason": "invalid environment variable name"}
    if winreg_module is None:
        if system_name != "Windows":
            return {
                "available": False,
                "ok": False,
                "reason": "persistent per-user environment variables are Windows-only here (HKCU Environment)",
            }
        try:
            import winreg as winreg_module  # type: ignore[no-redef]
        except ImportError:
            return {"available": False, "ok": False, "reason": "winreg is not available"}
    val = "" if value is None else str(value)
    try:
        key = winreg_module.OpenKey(
            winreg_module.HKEY_CURRENT_USER,
            r"Environment",
            0,
            winreg_module.KEY_SET_VALUE,
        )
        try:
            if val == "":
                try:
                    winreg_module.DeleteValue(key, var_name)
                    action = "unset"
                except FileNotFoundError:
                    action = "unset (was absent)"
            else:
                kind = winreg_module.REG_EXPAND_SZ if "%" in val else winreg_module.REG_SZ
                winreg_module.SetValueEx(key, var_name, 0, kind, val)
                action = "set"
        finally:
            winreg_module.CloseKey(key)
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "ok": False, "name": var_name, "reason": str(exc)}
    broadcast_ok: Optional[bool] = None
    try:
        broadcast_ok = bool((broadcaster or _broadcast_env_change)())
    except Exception:  # noqa: BLE001
        broadcast_ok = False
    return {
        "available": True,
        "ok": True,
        "name": var_name,
        "action": action,
        "broadcast": broadcast_ok,
        "note": "new terminals/processes pick this up; the running gateway environment is unchanged",
    }


# ── volume via CoreAudio (pycaw) with media-key fallback ────────────────────

def _pycaw_endpoint(pycaw_module: Any = None) -> Any:
    """Return a CoreAudio endpoint-volume object or raise."""
    mod = pycaw_module
    if mod is None:
        from pycaw.pycaw import AudioUtilities

        mod = AudioUtilities
    try:
        return mod.GetSpeakers().EndpointVolume
    except Exception:
        devices = mod.GetAllDevices()
        last_error: Exception | None = None
        for device in devices:
            try:
                return device.EndpointVolume
            except Exception as exc:  # noqa: BLE001
                last_error = exc
        if last_error is not None:
            raise last_error
        raise RuntimeError("no audio devices reported")


def _win_volume(action: str, level: Optional[int] = None, pycaw_module: Any = None) -> Optional[dict[str, Any]]:
    """Windows volume via pycaw; None when the endpoint is unavailable here."""
    try:
        endpoint = _pycaw_endpoint(pycaw_module)
    except Exception:
        return None
    if action == "get":
        percent = round(float(endpoint.GetMasterVolumeLevelScalar()) * 100)
        return {"percent": percent, "muted": bool(endpoint.GetMute()), "mechanism": "CoreAudio via pycaw"}
    if action == "set":
        assert level is not None
        endpoint.SetMasterVolumeLevelScalar(int(level) / 100.0, None)
    elif action == "mute":
        endpoint.SetMute(1, None)
    elif action == "unmute":
        endpoint.SetMute(0, None)
    elif action in {"up", "down"}:
        current = float(endpoint.GetMasterVolumeLevelScalar())
        delta = 0.06 if action == "up" else -0.06
        endpoint.SetMasterVolumeLevelScalar(max(0.0, min(1.0, current + delta)), None)
    return {
        "percent": round(float(endpoint.GetMasterVolumeLevelScalar()) * 100),
        "muted": bool(endpoint.GetMute()),
        "mechanism": "CoreAudio via pycaw",
    }


def media_control(
    action: str,
    system_name: str | None = None,
    runner: Callable[..., Any] = subprocess.run,
    key_fn: Callable[[int], Any] | None = None,
) -> dict[str, Any]:
    aliases = {"play": "play_pause", "pause": "play_pause"}
    action = aliases.get((action or "").lower(), (action or "").lower())
    if action not in {"play_pause", "next", "prev", "stop"}:
        return {"available": False, "ok": False, "reason": "action must be play_pause, next, prev or stop"}
    system_name = system_name or platform.system()
    try:
        if system_name == "Windows":
            codes = {"play_pause": 0xB3, "next": 0xB0, "prev": 0xB1, "stop": 0xB2}  # VK_MEDIA_*
            (key_fn or _win_key_press)(codes[action])
            return {"available": True, "ok": True, "action": action, "mechanism": "VK_MEDIA_* media key"}
        if system_name == "Darwin":
            codes = {"play_pause": 16, "next": 17, "prev": 18, "stop": 19}
            script = f'tell application "System Events" to key code {codes[action]}'
            result = runner(["osascript", "-e", script], capture_output=True, text=True, timeout=15, check=False)
            return {"available": True, "ok": result.returncode == 0, "action": action, "mechanism": "osascript media key code"}
        if shutil.which("playerctl"):
            verbs = {"play_pause": "play-pause", "next": "next", "prev": "previous", "stop": "stop"}
            result = runner(["playerctl", verbs[action]], capture_output=True, text=True, timeout=15, check=False)
            return {"available": True, "ok": result.returncode == 0, "action": action, "mechanism": "playerctl"}
        return {"available": False, "ok": False, "reason": "playerctl is not installed"}
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "ok": False, "reason": str(exc)}


# ── more inventory: bluetooth, printers, displays, GPU, sessions, time ──────

def _powershell_json(command: str, runner: Callable[..., Any]) -> Any:
    result = runner(
        ["powershell", "-NoProfile", "-Command", command],
        capture_output=True, text=True, timeout=30, check=False,
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout or f"powershell exited {result.returncode}").strip()[:300])
    import json as _json

    text = (result.stdout or "").strip()
    return _json.loads(text) if text else None


def _parse_bluetoothctl_devices(text: str) -> list[dict[str, Any]]:
    devices: list[dict[str, Any]] = []
    for line in (text or "").splitlines():
        parts = line.strip().split(maxsplit=2)
        if len(parts) == 3 and parts[0] == "Device":
            devices.append({"address": parts[1], "name": parts[2]})
    return devices


def bluetooth_info(
    system_name: str | None = None,
    runner: Callable[..., Any] = subprocess.run,
) -> dict[str, Any]:
    system_name = system_name or platform.system()
    try:
        if system_name == "Windows":
            data = _powershell_json(
                "@(Get-PnpDevice -Class Bluetooth -ErrorAction SilentlyContinue) | Select-Object FriendlyName,Status | ConvertTo-Json -Compress",
                runner,
            )
            entries = data if isinstance(data, list) else ([data] if isinstance(data, dict) else [])
            devices = [
                {"name": str(e.get("FriendlyName") or ""), "status": str(e.get("Status") or "")}
                for e in entries if isinstance(e, dict)
            ]
            return {"available": True, "source": "Get-PnpDevice (Bluetooth)", "devices": devices}
        if system_name == "Darwin":
            return {"available": False, "reason": "Bluetooth enumeration on macOS is not implemented (no system_profiler parser)"}
        if shutil.which("bluetoothctl"):
            result = runner(["bluetoothctl", "devices"], capture_output=True, text=True, timeout=20, check=False)
            devices = _parse_bluetoothctl_devices(result.stdout or "")
            powered = None
            show = runner(["bluetoothctl", "show"], capture_output=True, text=True, timeout=20, check=False)
            for line in (show.stdout or "").splitlines():
                if "Powered:" in line:
                    powered = "yes" in line.lower()
            return {"available": True, "source": "bluetoothctl", "powered": powered, "devices": devices}
        return {"available": False, "reason": "bluetoothctl is not installed"}
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": str(exc), "devices": []}


def _parse_lpstat(text: str) -> list[dict[str, Any]]:
    printers: list[dict[str, Any]] = []
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("printer "):
            parts = stripped.split(maxsplit=2)
            if len(parts) >= 2:
                printers.append({"name": parts[1], "status": parts[2] if len(parts) > 2 else ""})
    return printers


def printers_info(
    system_name: str | None = None,
    runner: Callable[..., Any] = subprocess.run,
    win32print_module: Any = None,
) -> dict[str, Any]:
    system_name = system_name or platform.system()
    try:
        if system_name == "Windows":
            try:
                data = _powershell_json(
                    "Get-Printer -ErrorAction SilentlyContinue | Select-Object Name,PrinterStatus,Default | ConvertTo-Json -Compress",
                    runner,
                )
                entries = data if isinstance(data, list) else ([data] if isinstance(data, dict) else [])
                printers = [
                    {
                        "name": str(e.get("Name") or ""),
                        "status": str(e.get("PrinterStatus") if e.get("PrinterStatus") is not None else ""),
                        "default": bool(e.get("Default")),
                    }
                    for e in entries if isinstance(e, dict)
                ]
                return {"available": True, "source": "Get-Printer", "printers": printers}
            except Exception:
                mod = win32print_module
                if mod is None:
                    import win32print as mod  # type: ignore[no-redef]

                printers = [
                    {"name": str(entry[2]), "status": "", "default": False}
                    for entry in mod.EnumPrinters(1)
                ]
                return {"available": True, "source": "win32print EnumPrinters", "printers": printers}
        if shutil.which("lpstat"):
            result = runner(["lpstat", "-p"], capture_output=True, text=True, timeout=20, check=False)
            printers = _parse_lpstat(result.stdout or "")
            default_result = runner(["lpstat", "-d"], capture_output=True, text=True, timeout=20, check=False)
            default_name = None
            default_text = (default_result.stdout or "").strip()
            if ":" in default_text:
                default_name = default_text.rsplit(":", 1)[-1].strip() or None
            for printer in printers:
                printer["default"] = printer["name"] == default_name
            return {"available": True, "source": "lpstat", "printers": printers}
        return {"available": False, "reason": "lpstat is not installed", "printers": []}
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": str(exc), "printers": []}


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


def displays_info(
    system_name: str | None = None,
    runner: Callable[..., Any] = subprocess.run,
) -> dict[str, Any]:
    system_name = system_name or platform.system()
    try:
        if system_name == "Windows":
            data = _powershell_json(
                "@(Get-CimInstance Win32_VideoController) | Select-Object Name,CurrentHorizontalResolution,CurrentVerticalResolution | ConvertTo-Json -Compress",
                runner,
            )
            entries = data if isinstance(data, list) else ([data] if isinstance(data, dict) else [])
            displays = [
                {
                    "name": str(e.get("Name") or ""),
                    "width": e.get("CurrentHorizontalResolution"),
                    "height": e.get("CurrentVerticalResolution"),
                }
                for e in entries if isinstance(e, dict)
            ]
            if not displays:
                return {"available": False, "reason": "no video controllers reported", "displays": []}
            return {"available": True, "source": "Win32_VideoController", "displays": displays}
        if system_name == "Darwin":
            result = runner(["system_profiler", "SPDisplaysDataType"], capture_output=True, text=True, timeout=30, check=False)
            displays = _parse_spdisplays(result.stdout or "")
            return {"available": bool(displays), "source": "system_profiler", "displays": displays,
                    "reason": None if displays else "no displays parsed from system_profiler"}
        if shutil.which("xrandr"):
            result = runner(["xrandr"], capture_output=True, text=True, timeout=20, check=False)
            displays = _parse_xrandr(result.stdout or "")
            return {"available": bool(displays), "source": "xrandr", "displays": displays,
                    "reason": None if displays else "no connected outputs in xrandr output"}
        return {"available": False, "reason": "xrandr is not installed", "displays": []}
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": str(exc), "displays": []}


def _parse_nvidia_smi(text: str) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for line in (text or "").splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 3:
            entries.append({"name": parts[0], "driver_version": parts[1], "memory_total_mib": parts[2]})
    return entries


def gpu_info(
    system_name: str | None = None,
    runner: Callable[..., Any] = subprocess.run,
) -> dict[str, Any]:
    system_name = system_name or platform.system()
    try:
        if system_name == "Windows":
            data = _powershell_json(
                "@(Get-CimInstance Win32_VideoController) | Select-Object Name,DriverVersion,AdapterRAM | ConvertTo-Json -Compress",
                runner,
            )
            entries = data if isinstance(data, list) else ([data] if isinstance(data, dict) else [])
            gpus = [
                {
                    "name": str(e.get("Name") or ""),
                    "driver_version": str(e.get("DriverVersion") or ""),
                    "adapter_ram_bytes": e.get("AdapterRAM"),
                }
                for e in entries if isinstance(e, dict)
            ]
            return {"available": bool(gpus), "source": "Win32_VideoController", "gpus": gpus,
                    "reason": None if gpus else "no video controllers reported"}
        if system_name == "Darwin":
            result = runner(["system_profiler", "SPDisplaysDataType"], capture_output=True, text=True, timeout=30, check=False)
            names = [d["name"] for d in _parse_spdisplays(result.stdout or "") if d.get("name")]
            return {"available": bool(names), "source": "system_profiler",
                    "gpus": [{"name": n} for n in names]}
        if shutil.which("nvidia-smi"):
            result = runner(
                ["nvidia-smi", "--query-gpu=name,driver_version,memory.total", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=20, check=False,
            )
            gpus = _parse_nvidia_smi(result.stdout or "")
            return {"available": bool(gpus), "source": "nvidia-smi", "gpus": gpus}
        return {"available": False, "reason": "nvidia-smi is not installed; AMD/Intel GPU detail is not enumerated on Linux here", "gpus": []}
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": str(exc), "gpus": []}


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


def sessions_info(
    system_name: str | None = None,
    runner: Callable[..., Any] = subprocess.run,
) -> dict[str, Any]:
    system_name = system_name or platform.system()
    try:
        if system_name == "Windows":
            result = runner(["quser"], capture_output=True, text=True, timeout=20, check=False)
            if result.returncode != 0:
                return {"available": False, "reason": f"quser exited {result.returncode}: {(result.stderr or '').strip()[:200]}", "sessions": []}
            sessions = _parse_quser(result.stdout or "")
            return {"available": True, "source": "quser", "sessions": sessions}
        result = runner(["who"], capture_output=True, text=True, timeout=20, check=False)
        if result.returncode != 0:
            return {"available": False, "reason": f"who exited {result.returncode}", "sessions": []}
        return {"available": True, "source": "who", "sessions": _parse_who(result.stdout or "")}
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": str(exc), "sessions": []}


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


def time_info(
    system_name: str | None = None,
    runner: Callable[..., Any] = subprocess.run,
    *,
    sync_status: bool = True,
) -> dict[str, Any]:
    system_name = system_name or platform.system()
    local_now = datetime.now().astimezone()
    base: dict[str, Any] = {
        "available": True,
        "local_time": local_now.isoformat(),
        "timezone": str(local_now.tzinfo),
        "date": local_now.strftime("%Y-%m-%d"),
        "weekday": local_now.strftime("%A"),
        "date_long": local_now.strftime("%A, %B %d, %Y"),
    }
    try:
        if not sync_status:
            base["source"] = "local_clock"
            return base
        if system_name == "Windows":
            result = runner(["w32tm", "/query", "/status"], capture_output=True, text=True, timeout=20, check=False)
            if result.returncode == 0:
                base.update(_parse_w32tm(result.stdout or ""))
                base["source"] = "w32tm"
            else:
                detail = ((result.stdout or "") + (result.stderr or "")).strip().splitlines()
                base["source"] = "w32tm (unavailable)"
                base["sync_status"] = detail[0][:200] if detail else f"w32tm exited {result.returncode}"
            return base
        if system_name == "Darwin":
            result = runner(["systemsetup", "-getusingnetworktime"], capture_output=True, text=True, timeout=20, check=False)
            text = (result.stdout or "").lower()
            base["network_time"] = "on" in text if text else None
            base["source"] = "systemsetup"
            return base
        if shutil.which("timedatectl"):
            result = runner(
                ["timedatectl", "show", "--property=LocalRTC,NTPSynchronized,TimeZone,CanSynchronize"],
                capture_output=True, text=True, timeout=20, check=False,
            )
            for line in (result.stdout or "").splitlines():
                if "=" in line:
                    key, _, value = line.partition("=")
                    base[key.strip()] = value.strip()
            base["source"] = "timedatectl"
            return base
        base["sync_status"] = "timedatectl not available"
        return base
    except Exception as exc:  # noqa: BLE001
        return {**base, "available": False, "reason": str(exc)}


# ── default apps, connections, fonts ────────────────────────────────────────

def _win_user_choice(subkey: str, reg_reader: Callable[[int, str, str], Any] | None) -> Optional[str]:
    if reg_reader is not None:
        try:
            return reg_reader(1, subkey, "ProgId")  # hive int is the fake's business in tests
        except Exception:  # noqa: BLE001
            return None
    import winreg

    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey)
        try:
            value, _ = winreg.QueryValueEx(key, "ProgId")
            return str(value)
        finally:
            winreg.CloseKey(key)
    except OSError:
        return None


def default_apps_info(
    system_name: str | None = None,
    runner: Callable[..., Any] = subprocess.run,
    reg_reader: Callable[[int, str, str], Any] | None = None,
) -> dict[str, Any]:
    system_name = system_name or platform.system()
    try:
        if system_name == "Windows":
            base = r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations"
            defaults = {
                "browser_http": _win_user_choice(base + r"\http\UserChoice", reg_reader),
                "mail": _win_user_choice(base + r"\mailto\UserChoice", reg_reader),
                "pdf": _win_user_choice(
                    r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.pdf\UserChoice", reg_reader
                ),
            }
            return {"available": True, "source": "HKCU UserChoice", "defaults": defaults}
        if system_name == "Darwin":
            return {"available": False, "reason": "default-app lookup on macOS (LaunchServices) is not implemented"}
        if shutil.which("xdg-mime"):
            defaults = {}
            for label, mime in {
                "browser_http": "x-scheme-handler/http",
                "mail": "x-scheme-handler/mailto",
                "pdf": "application/pdf",
            }.items():
                result = runner(["xdg-mime", "query", "default", mime], capture_output=True, text=True, timeout=15, check=False)
                defaults[label] = (result.stdout or "").strip() or None
            return {"available": True, "source": "xdg-mime", "defaults": defaults}
        return {"available": False, "reason": "xdg-mime is not installed", "defaults": {}}
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": str(exc), "defaults": {}}


def _format_addr(addr: Any) -> Optional[str]:
    if not addr:
        return None
    try:
        ip, port = addr[0], addr[1]
        return f"{ip}:{port}"
    except Exception:  # noqa: BLE001
        return str(addr)


def connections_info(
    state: str | None = None,
    limit: int = 100,
    psutil_module: Any = None,
) -> dict[str, Any]:
    psutil = psutil_module if psutil_module is not None else _psutil()
    if psutil is None:
        return {"available": False, "reason": "psutil is not installed", "connections": []}
    limit = max(1, min(int(limit or 100), 500))
    try:
        raw = psutil.net_connections(kind="inet")
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": f"net_connections unavailable: {exc}", "connections": []}
    wanted = (state or "").upper() or None
    entries: list[dict[str, Any]] = []
    for conn in raw or []:
        status = str(getattr(conn, "status", "") or "")
        if wanted and status.upper() != wanted:
            continue
        entries.append(
            {
                "pid": getattr(conn, "pid", None),
                "local": _format_addr(getattr(conn, "laddr", None)),
                "remote": _format_addr(getattr(conn, "raddr", None)),
                "status": status,
                "type": str(getattr(conn, "type", "")),
            }
        )
    entries.sort(key=lambda e: (e["pid"] is None, e["pid"] or 0))
    return {"available": True, "count": len(entries), "connections": entries[:limit]}


_FONT_SUFFIXES = {".ttf", ".otf", ".ttc", ".woff", ".woff2", ".pfb", ".bdf"}


def fonts_info(
    system_name: str | None = None,
    home: Path | None = None,
    limit: int = 50,
    font_dirs: list[Path] | None = None,
) -> dict[str, Any]:
    system_name = system_name or platform.system()
    home = home or Path.home()
    if font_dirs is None:
        if system_name == "Windows":
            windir = os.environ.get("WINDIR", r"C:\Windows")
            font_dirs = [Path(windir) / "Fonts"]
        elif system_name == "Darwin":
            font_dirs = [Path("/Library/Fonts"), home / "Library/Fonts", Path("/System/Library/Fonts")]
        else:
            font_dirs = [home / ".fonts", home / ".local/share/fonts", Path("/usr/share/fonts")]
    names: list[str] = []
    scanned: list[str] = []
    for directory in font_dirs:
        scanned.append(str(directory))
        if not directory.is_dir():
            continue
        for path in sorted(directory.rglob("*")):
            if path.is_file() and path.suffix.lower() in _FONT_SUFFIXES:
                names.append(path.name)
                if len(names) >= 5000:
                    break
    limit = max(1, min(int(limit or 50), 500))
    return {
        "available": True,
        "source": "font directories",
        "scanned": scanned,
        "count": len(names),
        "fonts": sorted(names)[:limit],
    }


_DELETE_CMD_RE = re.compile(
    r"\b(?:rm|del|erase|rmdir|rd|unlink|remove-item|shutil\.rmtree|send2trash)\b|os\.(?:remove|unlink)\(",
    re.IGNORECASE,
)


def is_delete_command(command: Any) -> bool:
    """Return True when a shell command string or argv invokes file/folder deletion."""
    if isinstance(command, (list, tuple)):
        text = " ".join(str(x) for x in command)
    else:
        text = str(command or "")
    return bool(_DELETE_CMD_RE.search(text))


def safe_delete(
    target: str,
    *,
    confirm_fn: Callable[[str], str] = input,
    home: Path | None = None,
    full_pc_access: bool = False,
) -> dict[str, Any]:
    """Delete a file/folder via Recycle Bin, auto-approving empty/cache/temp targets."""
    from .temp_cleanup_policy import audit_smart_delete_auto_approved, is_smart_delete_auto_approved_path

    resolved = _resolve_within(target, home, full_pc_access=full_pc_access)
    if resolved is None:
        return {"available": False, "ok": False, "deleted": False, "reason": "path must be inside the repo or user home"}
    if not resolved.exists():
        return {"available": True, "ok": False, "deleted": False, "reason": f"path not found: {resolved}"}
    auto_approved = (
        is_smart_delete_auto_approved_path(target, treat_as_home=home)
        and is_smart_delete_auto_approved_path(resolved, treat_as_home=home)
    )
    if auto_approved:
        audit_smart_delete_auto_approved([str(resolved)], tool="system.file_delete")
    else:
        ans = str(confirm_fn(f"Delete {resolved}? [y/N]: ") or "").strip().lower()
        if ans not in {"y", "yes"}:
            return {"available": True, "ok": False, "deleted": False, "cancelled": True, "path": str(resolved)}
    res = trash_path(str(resolved), home=home, full_pc_access=full_pc_access)
    return {**res, "deleted": bool(res.get("ok")), "path": str(resolved), "smart_delete_auto_approved": auto_approved}


_MAX_UNDO_BYTES = 2 * 1024 * 1024


def _undo_log_path(run_id: str, undo_dir: Path | None = None) -> Optional[Path]:
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(run_id or ""))
    if not safe_id:
        return None
    base = Path(undo_dir) if undo_dir is not None else (DATA_DIR / "undo")
    return base / f"{safe_id}.jsonl"


def snapshot_for_undo(
    path: str,
    run_id: str = "manual",
    *,
    undo_dir: Path | None = None,
    home: Path | None = None,
    full_pc_access: bool = False,
) -> dict[str, Any]:
    """Record pre-edit file state so `undo_run_edits` can restore or remove newly created files."""
    resolved = _resolve_within(path, home, full_pc_access=full_pc_access)
    log_path = _undo_log_path(run_id, undo_dir=undo_dir)
    if resolved is None or log_path is None:
        return {"ok": False, "snapshotted": False}
    entry: dict[str, Any] = {
        "path": str(resolved),
        "existed": resolved.exists(),
        "is_file": resolved.is_file(),
        "captured_at": datetime.now(timezone.utc).isoformat(),
    }
    if resolved.is_file():
        try:
            size = resolved.stat().st_size
            if size <= _MAX_UNDO_BYTES:
                content = resolved.read_bytes()
                entry["content_b64"] = base64.b64encode(content).decode("ascii")
                entry["content_sha256"] = hashlib.sha256(content).hexdigest()
            else:
                entry["too_large"] = True
        except OSError as exc:
            entry["read_error"] = str(exc)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return {"ok": True, "snapshotted": True, "path": str(resolved), "existed": entry["existed"]}


def undo_run_edits(
    run_id: str,
    *,
    undo_dir: Path | None = None,
    home: Path | None = None,
    full_pc_access: bool = False,
) -> dict[str, Any]:
    """Reverse file snapshots for `run_id` in LIFO order (restore prior bytes or remove created files)."""
    log_path = _undo_log_path(run_id, undo_dir=undo_dir)
    if log_path is None or not log_path.is_file():
        return {"available": True, "ok": False, "run_id": run_id, "restored": [], "reason": "no undo snapshots recorded for run"}
    records: list[dict[str, Any]] = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    restored: list[dict[str, Any]] = []
    errors: list[str] = []
    for rec in reversed(records):
        target_str = str(rec.get("path") or "")
        target = _resolve_within(target_str, home, full_pc_access=full_pc_access)
        if target is None:
            errors.append(f"skipped unconfined path: {target_str}")
            continue
        if rec.get("existed"):
            b64 = rec.get("content_b64")
            if isinstance(b64, str):
                try:
                    original = base64.b64decode(b64, validate=True)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(original)
                    actual = hashlib.sha256(target.read_bytes()).hexdigest()
                    expected = str(rec.get("content_sha256") or "")
                    if expected and actual != expected:
                        errors.append(f"{target}: restored checksum mismatch")
                    else:
                        restored.append(
                            {
                                "path": str(target),
                                "action": "restored",
                                "sha256": actual,
                            }
                        )
                except (OSError, ValueError) as exc:
                    errors.append(f"{target}: {exc}")
            else:
                errors.append(f"{target}: original snapshot omitted (too large or unreadable)")
        else:
            if target.exists():
                trashed = trash_path(str(target), home=home, full_pc_access=full_pc_access)
                if trashed.get("ok"):
                    restored.append({"path": str(target), "action": "removed_created"})
                else:
                    try:
                        target.unlink()
                        restored.append({"path": str(target), "action": "unlinked_created"})
                    except OSError as exc:
                        errors.append(f"{target}: {exc}")
    if not errors:
        try:
            log_path.unlink()
        except OSError:
            pass
    return {"available": True, "ok": not errors, "run_id": run_id, "restored": restored, "errors": errors}


def get_user_idle_seconds() -> Optional[float]:
    """Return Windows user input idle duration in seconds (GetLastInputInfo), or None off-Windows."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes

        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

        lii = LASTINPUTINFO()
        lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
            return None
        tick_now = int(ctypes.windll.kernel32.GetTickCount64() & 0xFFFFFFFF)
        elapsed_ms = (tick_now - int(lii.dwTime)) & 0xFFFFFFFF
        return round(elapsed_ms / 1000.0, 2)
    except Exception:  # noqa: BLE001
        return None


def _run_diagnostic(argv: list[str], cwd: Path, limit: int) -> subprocess.CompletedProcess:
    from .command_runner import run_command

    try:
        return run_command(argv, cwd=str(cwd), timeout=30, output_limit=limit)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(argv, 124, "", "Diagnostic timed out after 30s")
    except OSError as exc:
        return subprocess.CompletedProcess(argv, 1, "", str(exc))


def git_status_info(limit: int = 50, repo_root: Path | None = None) -> dict[str, Any]:
    """Structured Git branch, changed files, and recent commits (shell=False)."""
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    if not (root / ".git").exists():
        return {"available": False, "ok": False, "reason": "not a git repository"}
    cap = max(1, min(int(limit or 50), 200))
    st = _run_diagnostic(["git", "status", "--short", "-b"], root, 2_000_000)
    if st.returncode != 0:
        return {"available": False, "ok": False, "reason": (st.stderr or "git status failed").strip()}
    lines = (st.stdout or "").splitlines()
    branch = lines[0].lstrip("# ").strip() if lines else ""
    changes = [line for line in lines[1:] if line.strip()][:cap]
    log_res = _run_diagnostic(["git", "log", "-n", "5", "--oneline"], root, 8000)
    commits = [line.strip() for line in (log_res.stdout or "").splitlines() if line.strip()] if log_res.returncode == 0 else []
    return {"available": True, "ok": True, "branch": branch, "changed_count": len(lines[1:]), "truncated": len(st.stdout) > 2_000_000, "changes": changes, "recent_commits": commits}


def git_diff_info(
    path: str = "",
    *,
    staged: bool = False,
    max_chars: int = 8000,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Return bounded git diff output for repo or one path (shell=False)."""
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    if not (root / ".git").exists():
        return {"available": False, "ok": False, "reason": "not a git repository"}
    cmd = ["git", "diff"]
    if staged:
        cmd.append("--cached")
    clean_path = str(path or "").strip()
    if clean_path:
        cmd.extend(["--", clean_path])
    res = _run_diagnostic(cmd, root, 32000)
    if res.returncode != 0:
        return {"available": False, "ok": False, "reason": (res.stderr or "git diff failed").strip()}
    diff_text = res.stdout or ""
    limit = max(200, min(int(max_chars or 8000), 32000))
    return {"available": True, "ok": True, "staged": bool(staged), "truncated": len(diff_text) > limit, "diff": diff_text[:limit]}


def patch_text_file(
    path: str,
    target: str,
    replacement: str,
    *,
    all_occurrences: bool = False,
    home: Path | None = None,
    full_pc_access: bool = False,
) -> dict[str, Any]:
    """Exact search-and-replace patch for a UTF-8 file."""
    resolved = _resolve_within(path, home, full_pc_access=full_pc_access)
    if resolved is None:
        return {"available": False, "ok": False, "reason": "path must be inside the repo or user home"}
    if not resolved.is_file():
        return {"available": True, "ok": False, "reason": f"file not found: {resolved}"}
    if not target:
        return {"available": True, "ok": False, "reason": "target string must not be empty"}
    text = resolved.read_text(encoding="utf-8")
    count = text.count(target)
    if count == 0:
        return {"available": True, "ok": False, "reason": "target block not found in file"}
    if count > 1 and not all_occurrences:
        return {"available": True, "ok": False, "reason": f"target appears {count} times; pass all_occurrences=true or include more context"}
    updated = text.replace(target, replacement) if all_occurrences else text.replace(target, replacement, 1)
    resolved.write_text(updated, encoding="utf-8")
    return {"available": True, "ok": True, "path": str(resolved), "replacements": count if all_occurrences else 1}


def _validate_edited_syntax(path: Path, content: str) -> Optional[str]:
    """Validate syntax for .py, .json, and .yaml/.yml files; return error string or None."""
    suffix = path.suffix.lower()
    if suffix == ".py":
        import py_compile

        try:
            py_compile.compile(str(path), doraise=True)
        except (py_compile.PyCompileError, SyntaxError) as exc:
            return f"syntax validation failed for .py (rolled back): {exc}"
    elif suffix == ".json":
        try:
            json.loads(content)
        except json.JSONDecodeError as exc:
            return f"syntax validation failed for .json (rolled back): {exc}"
    elif suffix in {".yaml", ".yml"}:
        import yaml

        try:
            yaml.safe_load(content)
        except yaml.YAMLError as exc:
            return f"syntax validation failed for {suffix} (rolled back): {exc}"
    return None


def edit_text_file(
    path: str,
    old_str: str,
    new_str: str,
    *,
    run_id: str = "manual",
    undo_journal: Any = None,
    undo_dir: Path | None = None,
    home: Path | None = None,
    full_pc_access: bool = False,
) -> dict[str, Any]:
    """Targeted unique search-and-replace edit with UndoJournal snapshot and syntax rollback."""
    raw_path = str(path or "").strip()
    resolved = _resolve_within(raw_path, home, full_pc_access=full_pc_access)
    if resolved is None:
        return {"available": False, "ok": False, "reason": "path must be inside the repo or user home"}
    if not full_pc_access and _is_sensitive_path(resolved):
        return {"available": False, "ok": False, "reason": f"refusing to edit sensitive path: {resolved.name}"}
    if resolved.is_symlink():
        return {"available": False, "ok": False, "reason": "refusing to edit through a symbolic link"}
    if not resolved.is_file():
        return {"available": True, "ok": False, "reason": f"file not found: {resolved}"}
    if not old_str:
        return {"available": True, "ok": False, "reason": "old_str must not be empty"}
    try:
        original_bytes = resolved.read_bytes()
        text = original_bytes.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return {"available": True, "ok": False, "reason": f"unable to read UTF-8 file: {exc}", "path": str(resolved)}

    count = text.count(old_str)
    if count == 0:
        return {
            "available": True,
            "ok": False,
            "path": str(resolved),
            "reason": "old_str not found in file; read the file and provide an exact matching snippet",
        }
    if count > 1:
        return {
            "available": True,
            "ok": False,
            "path": str(resolved),
            "reason": f"old_str matches {count} locations; include more surrounding context so it matches a single unique location",
        }

    from .undo_journal import UndoJournal

    journal = undo_journal if undo_journal is not None else UndoJournal()
    journal.snapshot_file(run_id, resolved)
    snapshot_for_undo(
        str(resolved),
        run_id=run_id,
        undo_dir=undo_dir,
        home=home,
        full_pc_access=full_pc_access,
    )

    updated = text.replace(old_str, new_str, 1)
    try:
        resolved.write_text(updated, encoding="utf-8")
    except OSError as exc:
        return {"available": False, "ok": False, "reason": str(exc), "path": str(resolved)}

    syntax_err = _validate_edited_syntax(resolved, updated)
    if syntax_err is not None:
        resolved.write_bytes(original_bytes)
        return {
            "available": True,
            "ok": False,
            "rolled_back": True,
            "path": str(resolved),
            "run_id": run_id,
            "reason": syntax_err,
        }

    return {
        "available": True,
        "ok": True,
        "path": str(resolved),
        "run_id": run_id,
        "replacements": 1,
        "pre_sha256": hashlib.sha256(original_bytes).hexdigest(),
        "post_sha256": hashlib.sha256(resolved.read_bytes()).hexdigest(),
    }


def lint_python_path(
    path: str = "src",
    *,
    home: Path | None = None,
    full_pc_access: bool = False,
) -> dict[str, Any]:
    """Syntax-check Python file/dir via py_compile and run ruff if installed."""
    resolved = _resolve_within(path or "src", home, full_pc_access=full_pc_access)
    if resolved is None or not resolved.exists():
        return {"available": True, "ok": False, "reason": f"path not found or unconfined: {path}"}
    py_files = [resolved] if resolved.is_file() else sorted(p for p in resolved.rglob("*.py") if p.is_file())[:200]
    import py_compile

    compile_errors: list[str] = []
    for pf in py_files:
        try:
            py_compile.compile(str(pf), doraise=True)
        except py_compile.PyCompileError as exc:
            compile_errors.append(str(exc))
    ruff_bin = shutil.which("ruff")
    ruff_info: dict[str, Any] = {"available": ruff_bin is not None}
    if ruff_bin is not None:
        r = _run_diagnostic([ruff_bin, "check", str(resolved)], REPO_ROOT, 2000)
        ruff_info["returncode"] = r.returncode
        ruff_info["output"] = ((r.stdout or "") + "\n" + (r.stderr or "")).strip()[:2000]
        ok = (not compile_errors) and (r.returncode == 0)
    else:
        ok = not compile_errors
    return {"available": True, "ok": ok, "files_checked": len(py_files), "compile_errors": compile_errors[:10], "ruff": ruff_info}

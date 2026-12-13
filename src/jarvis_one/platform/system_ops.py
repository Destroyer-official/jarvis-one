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

import getpass
import locale
import os
import platform
import plistlib
import shlex
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .paths import ARTIFACTS_DIR, REPO_ROOT

MAX_OUTPUT_CHARS = 8_000
CLIPBOARD_MAX_CHARS = 100_000
AUTOSTART_LABEL = "com.jarvis.one.gateway"
SERVICE_NAME = "jarvis-one"
TASK_NAME = "JARVIS ONE Gateway"
RUN_VALUE_NAME = "JARVIS ONE Gateway"

USER_FOLDERS = {
    "home": "",
    "desktop": "Desktop",
    "documents": "Documents",
    "downloads": "Downloads",
    "pictures": "Pictures",
    "music": "Music",
    "videos": "Videos",
}

POWER_ACTIONS = ("sleep", "hibernate", "shutdown", "restart", "logoff")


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


def list_user_files(
    folder: str = "home",
    query: str = "",
    limit: int = 50,
    home: Path | None = None,
) -> dict[str, Any]:
    folder = (folder or "home").lower()
    if folder not in USER_FOLDERS:
        return {
            "available": False,
            "reason": f"unknown folder {folder!r}; choices: {', '.join(sorted(USER_FOLDERS))}",
            "files": [],
        }
    home_path = (home or Path.home()).resolve()
    target = (home_path / USER_FOLDERS[folder]).resolve()
    if not (target == home_path or home_path in target.parents):
        return {"available": False, "reason": "folder escapes the user home directory", "files": []}
    if not target.is_dir():
        return {"available": False, "reason": f"folder does not exist: {target}", "folder": folder, "files": []}
    limit = max(1, min(int(limit or 50), 200))
    needle = (query or "").lower()
    rows: list[dict[str, Any]] = []
    try:
        entries = list(target.iterdir())
    except OSError as exc:
        return {"available": False, "reason": str(exc), "folder": folder, "files": []}
    for entry in entries:
        if needle and needle not in entry.name.lower():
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
    return {"available": True, "folder": folder, "path": str(target), "files": rows[:limit]}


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
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme in {"http", "https"}:
        kind = "url"
    elif parsed.scheme in {"", "file"}:
        raw_path = parsed.path if parsed.scheme == "file" else value
        if not Path(raw_path).exists():
            return {"available": False, "reason": f"path does not exist: {raw_path}"}
        kind = "path"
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
            "sleep": ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
            "hibernate": ["rundll32.exe", "powrprof.dll,SetSuspendState", "1,1,0"],
            "shutdown": ["shutdown", "/s", "/t", "0"],
            "restart": ["shutdown", "/r", "/t", "0"],
            "logoff": ["shutdown", "/l"],
        },
        "Darwin": {
            "sleep": ["pmset", "sleepnow"],
            "hibernate": ["pmset", "sleepnow"],
            "shutdown": ["shutdown", "-h", "now"],
            "restart": ["shutdown", "-r", "now"],
            "logoff": ["osascript", "-e", 'tell application "System Events" to log out'],
        },
        "Linux": {
            "sleep": ["systemctl", "suspend"],
            "hibernate": ["systemctl", "hibernate"],
            "shutdown": ["systemctl", "poweroff"],
            "restart": ["systemctl", "reboot"],
            "logoff": ["systemctl", "exit"],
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


def service_plan(
    action: str = "install",
    system_name: str | None = None,
    home: Path | None = None,
    command: list[str] | None = None,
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
        return {
            "available": True,
            "system": system_name,
            "mechanism": "per-user logon startup (Scheduled Task, HKCU Run fallback)",
            "installed": bool(task_installed or autostart.get("installed")),
            "task_installed": task_installed,
            "autostart_installed": bool(autostart.get("installed")),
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
            if result.returncode != 0:
                ok = False
            results.append(entry)
        except Exception as exc:  # noqa: BLE001
            ok = False
            results.append({"argv": argv, "ok": False, "error": str(exc)})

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

"""Generic Windows package inventory, resolution, removal, and dual-source verification (D10).

Design contracts:
- Zero hardcoded application names or vendor-specific branches.
- Never returns raw registry ``UninstallString`` values and never passes them to a shell.
- Only dispatches typed, validated removal commands (``winget``, ``msiexec`` GUID, or
  ``Remove-AppxPackage`` via env-passed strictly validated ``PackageFullName``).
- Every mutation requires an exact, unambiguous package match and re-verifies absence
  against the primary provider plus a second applicable inventory source.
- Reports honest states: ``removed``, ``already_absent``, ``pending_restart``,
  ``inconsistent_inventory``, ``still_installed``, ``waiting_for_interactive``,
  ``cancelled``, ``blocked``, ``unknown``, ``failed``.
"""

from __future__ import annotations

import difflib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from . import system_ops

# Strict identifier validators (prevents shell/argument injection).
_MSI_GUID_RE = re.compile(
    r"^\{[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\}$"
)
_WINGET_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+\-]{1,127}$")
_SCOOP_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+\-]{0,63}$")
_APPX_FULLNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+\-]{2,200}$")
_CLI_TOOL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+\-]{0,63}$")
_SEARCH_QUERY_BAD_RE = re.compile(r"[;&|`$<>\"'\\\x00-\x1f\x7f]")
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_WORD_RE = re.compile(r"[a-z0-9]+")

_CANDIDATE_SCORE_THRESHOLD = 0.72
_NOISE_TOKENS = frozenset(
    {
        "the", "app", "application", "program", "software", "package",
        "uninstall", "remove", "delete", "install", "check", "is", "installed",
        "windows", "desktop", "my", "on", "in", "sys", "system", "pc",
    }
)

_WINDOWS_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def is_valid_msi_guid(value: str) -> bool:
    return bool(_MSI_GUID_RE.fullmatch(str(value or "").strip()))


def is_valid_winget_id(value: str) -> bool:
    text = str(value or "").strip()
    return bool(text) and not text.startswith("-") and bool(_WINGET_ID_RE.fullmatch(text))


def is_valid_scoop_id(value: str) -> bool:
    """Validate a Scoop package identifier (``pkg`` or ``bucket/pkg``)."""
    text = str(value or "").strip()
    if not text or text.startswith("-") or "\\" in text or ".." in text:
        return False
    parts = text.split("/")
    if len(parts) not in (1, 2):
        return False
    for part in parts:
        if not part or part in {".", ".."} or part.startswith("-"):
            return False
        if not _SCOOP_SEGMENT_RE.fullmatch(part):
            return False
    return True


def is_valid_appx_fullname(value: str) -> bool:
    text = str(value or "").strip()
    return bool(text) and not text.startswith("-") and bool(_APPX_FULLNAME_RE.fullmatch(text))


def _norm_text(value: str) -> str:
    return " ".join(_WORD_RE.findall(str(value or "").casefold())).strip()


def _query_tokens(value: str) -> tuple[str, list[str]]:
    raw = _WORD_RE.findall(str(value or "").casefold())
    filtered = [t for t in raw if t not in _NOISE_TOKENS]
    tokens = filtered or raw
    return " ".join(tokens).strip(), tokens


def _extract_msi_guid(text: str) -> str:
    raw = str(text or "")
    match = re.search(
        r"\{[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\}",
        raw,
    )
    if match and is_valid_msi_guid(match.group(0)):
        return match.group(0).upper()
    return ""


def _infer_architecture(raw_arch: str, key_path: str = "", install_location: str = "") -> str:
    low = str(raw_arch or "").strip().casefold()
    if low in {"x64", "amd64", "x86_64"}:
        return "x64"
    if low in {"x86", "i386", "win32"}:
        return "x86"
    if low in {"arm64", "aarch64"}:
        return "arm64"
    if "wow6432node" in key_path.casefold() or "program files (x86)" in install_location.casefold():
        return "x86"
    if "program files" in install_location.casefold():
        return "x64"
    return "unknown"


@dataclass(frozen=True)
class PackageRecord:
    """Normalized installed-package record. Never stores raw uninstall command strings."""

    id: str
    name: str
    provider: str  # registry | winget | scoop | appx | desktop | applications
    scope: str = "unknown"  # machine | user | unknown
    publisher: str = ""
    version: str = ""
    architecture: str = "unknown"
    install_location: str = ""
    product_code: str = ""
    winget_id: str = ""
    package_full_name: str = ""
    source: str = ""
    has_uninstall_string: bool = False
    quiet_uninstall_supported: bool = False
    non_removable: bool = False
    scoop_id: str = ""

    @property
    def removal_method(self) -> str:
        if self.non_removable:
            return "none"
        if self.winget_id and is_valid_winget_id(self.winget_id):
            return "winget"
        if self.scoop_id and is_valid_scoop_id(self.scoop_id):
            return "scoop"
        if self.package_full_name and is_valid_appx_fullname(self.package_full_name):
            return "appx"
        if self.product_code and is_valid_msi_guid(self.product_code):
            return "msiexec"
        return "none"

    def identity_digest(self) -> str:
        return "|".join(
            [
                self.provider,
                self.scope,
                self.architecture,
                self.id,
                self.version,
                self.publisher,
            ]
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "provider": self.provider,
            "scope": self.scope,
            "publisher": self.publisher,
            "version": self.version,
            "architecture": self.architecture,
            "install_location": self.install_location,
            "product_code": self.product_code,
            "winget_id": self.winget_id,
            "scoop_id": self.scoop_id,
            "package_full_name": self.package_full_name,
            "source": self.source,
            "has_uninstall_string": self.has_uninstall_string,
            "quiet_uninstall_supported": self.quiet_uninstall_supported,
            "non_removable": self.non_removable,
            "removal_method": self.removal_method,
        }


@dataclass(frozen=True)
class ProviderResult:
    """Result from a single inventory provider probe."""

    provider: str
    available: bool
    packages: tuple[PackageRecord, ...] = ()
    source: str = ""
    complete: bool = True
    error: str = ""

    def to_meta(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "available": self.available,
            "source": self.source,
            "count": len(self.packages),
            "complete": self.complete,
            "error": self.error,
        }


@dataclass(frozen=True)
class DispatchResult:
    """Outcome of a single typed provider uninstall invocation."""

    ok: bool
    returncode: Optional[int]
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    error: str = ""


ProviderFn = Callable[[], ProviderResult]
DispatchFn = Callable[[list[str], dict[str, str], float], DispatchResult]
RunningWindowsFn = Callable[[int], dict[str, Any]]


def _default_dispatch(
    argv: list[str],
    extra_env: dict[str, str],
    timeout: float,
    *,
    stdout_limit: int = 4000,
) -> DispatchResult:
    env = os.environ.copy()
    env.update(extra_env)
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": max(1.0, float(timeout)),
        "env": env,
        "shell": False,
    }
    if sys.platform == "win32" and _WINDOWS_NO_WINDOW:
        kwargs["creationflags"] = _WINDOWS_NO_WINDOW
    try:
        proc = subprocess.run(argv, **kwargs)
        stdout_raw = proc.stdout or ""
        stderr_raw = proc.stderr or ""
        return DispatchResult(
            ok=proc.returncode == 0,
            returncode=proc.returncode,
            stdout=stdout_raw[-stdout_limit:] if stdout_limit > 0 else stdout_raw,
            stderr=stderr_raw[-4000:],
        )
    except subprocess.TimeoutExpired:
        return DispatchResult(ok=False, returncode=None, timed_out=True, error="provider_timeout")
    except FileNotFoundError:
        return DispatchResult(ok=False, returncode=None, error="provider_binary_not_found")
    except OSError as exc:
        return DispatchResult(ok=False, returncode=None, error=str(exc))


# --------------------------------------------------------------------------- #
# Live OS inventory providers
# --------------------------------------------------------------------------- #


def _registry_entry_to_record(
    entry: Mapping[str, Any],
    *,
    scope: str,
    architecture: str,
    subkey_name: str,
    source: str,
) -> Optional[PackageRecord]:
    name = str(entry.get("DisplayName") or "").strip()
    if not name:
        return None
    publisher = str(entry.get("Publisher") or "").strip()
    version = str(entry.get("DisplayVersion") or "").strip()
    install_location = str(entry.get("InstallLocation") or "").strip()
    uninstall_str = str(entry.get("UninstallString") or "").strip()
    quiet_str = str(entry.get("QuietUninstallString") or "").strip()
    win_installer = bool(entry.get("WindowsInstaller"))
    no_remove = bool(entry.get("NoRemove"))

    product_code = ""
    if is_valid_msi_guid(subkey_name) and (win_installer or "msiexec" in uninstall_str.casefold() or "msiexec" in quiet_str.casefold()):
        product_code = subkey_name.upper()
    elif "msiexec" in uninstall_str.casefold() or "msiexec" in quiet_str.casefold():
        product_code = _extract_msi_guid(quiet_str) or _extract_msi_guid(uninstall_str)

    arch = _infer_architecture(architecture, source, install_location)
    rec_id = f"registry:{scope}:{arch}:{subkey_name}"
    return PackageRecord(
        id=rec_id,
        name=name,
        provider="registry",
        scope=scope,
        publisher=publisher,
        version=version,
        architecture=arch,
        install_location=install_location,
        product_code=product_code,
        source=source,
        has_uninstall_string=bool(uninstall_str or quiet_str),
        quiet_uninstall_supported=bool(quiet_str or product_code),
        non_removable=no_remove,
    )


def _windows_registry_provider(include_system_components: bool = False) -> ProviderResult:
    if sys.platform != "win32":
        return ProviderResult(provider="registry", available=False, complete=False, error="windows_only")
    try:
        import winreg
    except ImportError as exc:
        return ProviderResult(provider="registry", available=False, complete=False, error=str(exc))

    wow64_64 = getattr(winreg, "KEY_WOW64_64KEY", 0)
    wow64_32 = getattr(winreg, "KEY_WOW64_32KEY", 0)
    hives = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", winreg.KEY_READ | wow64_64, "machine", "x64", "HKLM64\\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", winreg.KEY_READ | wow64_32, "machine", "x86", "HKLM32\\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall", winreg.KEY_READ, "machine", "x86", "HKLM\\WOW6432Node\\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", winreg.KEY_READ, "user", "unknown", "HKCU\\Uninstall"),
    ]
    records: list[PackageRecord] = []
    errors: list[str] = []
    value_names = (
        "DisplayName",
        "Publisher",
        "DisplayVersion",
        "InstallLocation",
        "UninstallString",
        "QuietUninstallString",
        "WindowsInstaller",
        "SystemComponent",
        "NoRemove",
    )
    for hive, path, access, scope, arch, source in hives:
        try:
            key = winreg.OpenKey(hive, path, 0, access)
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
                    sub = winreg.OpenKey(key, sub_name, 0, access)
                except OSError:
                    continue
                entry: dict[str, Any] = {}
                try:
                    for vname in value_names:
                        try:
                            val, _ = winreg.QueryValueEx(sub, vname)
                            entry[vname] = val
                        except OSError:
                            pass
                finally:
                    winreg.CloseKey(sub)
                if not include_system_components and entry.get("SystemComponent") == 1:
                    continue
                rec = _registry_entry_to_record(
                    entry,
                    scope=scope,
                    architecture=arch,
                    subkey_name=sub_name,
                    source=source,
                )
                if rec is not None:
                    records.append(rec)
        except OSError as exc:
            errors.append(f"{source}:{exc}")
        finally:
            winreg.CloseKey(key)

    return ProviderResult(
        provider="registry",
        available=True,
        packages=tuple(records),
        source="windows-registry-uninstall",
        complete=not errors,
        error="; ".join(errors),
    )


def _parse_winget_list_table(output: str) -> list[PackageRecord]:
    """Parse ``winget list`` column-aligned output without assuming app names."""
    lines = [ln.rstrip("\r") for ln in str(output or "").splitlines() if ln.strip()]
    header_idx = -1
    for i, line in enumerate(lines):
        if "Name" in line and "Id" in line and "Version" in line:
            header_idx = i
            break
    if header_idx < 0:
        return []
    header = lines[header_idx]
    name_pos = header.find("Name")
    id_pos = header.find("Id", name_pos + 1)
    ver_pos = header.find("Version", id_pos + 1)
    avail_pos = header.find("Available", ver_pos + 1)
    src_pos = header.find("Source", ver_pos + 1)
    if min(name_pos, id_pos, ver_pos) < 0:
        return []

    ver_end = avail_pos if avail_pos > ver_pos else (src_pos if src_pos > ver_pos else None)
    records: list[PackageRecord] = []
    for line in lines[header_idx + 1 :]:
        stripped = line.strip()
        if not stripped or set(stripped) <= {"-", " ", "\u2500"}:
            continue
        if len(line) <= id_pos:
            continue
        name = line[name_pos:id_pos].strip()
        winget_id = line[id_pos:ver_pos].strip()
        version = line[ver_pos:ver_end].strip() if ver_end else line[ver_pos:].strip()
        source = line[src_pos:].strip() if src_pos > 0 and len(line) > src_pos else ""
        if not name or not winget_id:
            continue
        # Only mark winget_id usable when it passes strict validation and comes from winget/msstore or non-ARP id.
        valid_id = winget_id if is_valid_winget_id(winget_id) else ""
        scope = "unknown"
        if winget_id.startswith("ARP\\User\\"):
            scope = "user"
        elif winget_id.startswith("ARP\\Machine\\"):
            scope = "machine"
        arch = "x64" if "\\X64\\" in winget_id else ("x86" if "\\X86\\" in winget_id else "unknown")
        records.append(
            PackageRecord(
                id=f"winget:{winget_id}",
                name=name,
                provider="winget",
                scope=scope,
                version=version,
                architecture=arch,
                winget_id=valid_id if source.casefold() in {"winget", "msstore", ""} and not winget_id.startswith("ARP\\") else "",
                source=f"winget:{source}" if source else "winget",
                quiet_uninstall_supported=bool(valid_id and source.casefold() == "winget"),
            )
        )
    return records


def _windows_winget_provider(timeout: float = 25.0) -> ProviderResult:
    if sys.platform != "win32":
        return ProviderResult(provider="winget", available=False, complete=False, error="windows_only")
    winget = shutil.which("winget")
    if not winget:
        return ProviderResult(provider="winget", available=False, complete=False, error="winget_not_installed")
    res = _default_dispatch(
        [winget, "list", "--accept-source-agreements"],
        {},
        timeout,
        stdout_limit=2_000_000,
    )
    if res.timed_out:
        return ProviderResult(provider="winget", available=True, complete=False, source="winget", error="winget_timeout")
    if not res.ok:
        return ProviderResult(
            provider="winget",
            available=True,
            complete=False,
            source="winget",
            error=res.error or res.stderr.strip() or f"exit_{res.returncode}",
        )
    records = _parse_winget_list_table(res.stdout)
    return ProviderResult(
        provider="winget",
        available=True,
        packages=tuple(records),
        source="winget",
        complete=True,
    )


def _parse_appx_json(output: str, include_non_removable: bool = False) -> list[PackageRecord]:
    raw = str(output or "").strip()
    if not raw:
        return []
    start = min((i for i in (raw.find("["), raw.find("{")) if i >= 0), default=-1)
    if start < 0:
        return []
    data = json.loads(raw[start:])
    rows = data if isinstance(data, list) else ([data] if isinstance(data, dict) else [])
    records: list[PackageRecord] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        non_rem = bool(row.get("NonRemovable"))
        if non_rem and not include_non_removable:
            continue
        name = str(row.get("Name") or "").strip()
        full_name = str(row.get("PackageFullName") or "").strip()
        if not name or not full_name:
            continue
        valid_full = full_name if is_valid_appx_fullname(full_name) else ""
        records.append(
            PackageRecord(
                id=f"appx:{full_name}",
                name=name,
                provider="appx",
                scope="user",
                publisher=str(row.get("Publisher") or "").strip(),
                version=str(row.get("Version") or "").strip(),
                architecture=_infer_architecture(str(row.get("Architecture") or "")),
                package_full_name=valid_full,
                source="Get-AppxPackage",
                quiet_uninstall_supported=bool(valid_full and not non_rem),
                non_removable=non_rem,
            )
        )
    return records


def _windows_appx_provider(include_non_removable: bool = False, timeout: float = 20.0) -> ProviderResult:
    if sys.platform != "win32":
        return ProviderResult(provider="appx", available=False, complete=False, error="windows_only")
    pwsh = shutil.which("pwsh") or shutil.which("powershell")
    if not pwsh:
        return ProviderResult(provider="appx", available=False, complete=False, error="powershell_not_found")
    cmd = (
        "Get-AppxPackage | "
        "Select-Object Name,PackageFullName,Publisher,Version,Architecture,NonRemovable | "
        "ConvertTo-Json -Compress -Depth 2"
    )
    res = _default_dispatch(
        [pwsh, "-NoProfile", "-NonInteractive", "-Command", cmd],
        {},
        timeout,
        stdout_limit=4_000_000,
    )
    if res.timed_out:
        return ProviderResult(provider="appx", available=True, complete=False, source="appx", error="appx_timeout")
    if not res.ok:
        return ProviderResult(
            provider="appx",
            available=True,
            complete=False,
            source="appx",
            error=res.error or res.stderr.strip() or f"exit_{res.returncode}",
        )
    try:
        records = _parse_appx_json(res.stdout, include_non_removable=include_non_removable)
    except json.JSONDecodeError as exc:
        return ProviderResult(provider="appx", available=True, complete=False, source="appx", error=f"json_error:{exc}")
    return ProviderResult(
        provider="appx",
        available=True,
        packages=tuple(records),
        source="appx",
        complete=True,
    )


def _posix_inventory_provider() -> ProviderResult:
    data = system_ops.installed_apps(limit=1000)
    if not data.get("available"):
        return ProviderResult(
            provider="system",
            available=False,
            complete=False,
            source=str(data.get("source") or platform.system()),
            error=str(data.get("reason") or "unavailable"),
        )
    records = [
        PackageRecord(
            id=f"system:{idx}:{row.get('name', '')}",
            name=str(row.get("name") or "").strip(),
            provider="applications" if platform.system() == "Darwin" else "desktop",
            scope="unknown",
            publisher=str(row.get("publisher") or ""),
            version=str(row.get("version") or ""),
            install_location=str(row.get("install_location") or row.get("path") or ""),
            source=str(data.get("source") or ""),
        )
        for idx, row in enumerate(data.get("apps") or [])
        if str(row.get("name") or "").strip()
    ]
    return ProviderResult(
        provider="system",
        available=True,
        packages=tuple(records),
        source=str(data.get("source") or ""),
        complete=True,
    )


def _find_scoop_binary() -> str:
    """Locate the Scoop CLI executable/script without requiring a shell."""
    found = shutil.which("scoop")
    if found:
        return found
    if sys.platform != "win32":
        return ""
    candidates: list[Path] = []
    scoop_home = os.environ.get("SCOOP", "").strip()
    if scoop_home:
        candidates.append(Path(scoop_home) / "shims" / "scoop.ps1")
        candidates.append(Path(scoop_home) / "shims" / "scoop.cmd")
    userprofile = os.environ.get("USERPROFILE", "").strip()
    if userprofile:
        candidates.append(Path(userprofile) / "scoop" / "shims" / "scoop.ps1")
        candidates.append(Path(userprofile) / "scoop" / "shims" / "scoop.cmd")
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return ""


def _build_scoop_argv(scoop_bin: str, args: Sequence[str]) -> list[str]:
    """Build a ``shell=False`` argv for invoking Scoop (including ``.ps1`` shims)."""
    if not scoop_bin:
        return []
    if scoop_bin.casefold().endswith(".ps1"):
        pwsh = shutil.which("pwsh") or shutil.which("powershell")
        if not pwsh:
            return []
        return [pwsh, "-NoProfile", "-NonInteractive", "-File", scoop_bin, *args]
    return [scoop_bin, *args]


def _parse_scoop_list_output(output: str) -> list[PackageRecord]:
    """Parse modern table and legacy ``scoop list`` outputs."""
    clean = _ANSI_RE.sub("", str(output or ""))
    lines = [ln.rstrip("\r") for ln in clean.splitlines() if ln.strip()]
    if not lines:
        return []
    joined_low = clean.casefold()
    if "there aren't any apps installed" in joined_low or "no apps installed" in joined_low:
        return []

    records: list[PackageRecord] = []
    header_idx = -1
    for i, line in enumerate(lines):
        if "Name" in line and "Version" in line:
            header_idx = i
            break

    if header_idx >= 0:
        header = lines[header_idx]
        name_pos = header.find("Name")
        ver_pos = header.find("Version", name_pos + 1)
        src_pos = header.find("Source", ver_pos + 1)
        upd_pos = header.find("Updated", ver_pos + 1)
        info_pos = header.find("Info", ver_pos + 1)
        if min(name_pos, ver_pos) < 0:
            return []

        ver_end_cands = [p for p in (src_pos, upd_pos, info_pos) if p > ver_pos]
        ver_end = min(ver_end_cands) if ver_end_cands else None
        src_end_cands = [p for p in (upd_pos, info_pos) if src_pos > 0 and p > src_pos]
        src_end = min(src_end_cands) if src_end_cands else None

        for line in lines[header_idx + 1 :]:
            stripped = line.strip()
            if not stripped or set(stripped) <= {"-", " ", "\u2500"}:
                continue
            if len(line) <= ver_pos:
                continue
            name = line[name_pos:ver_pos].strip()
            version = (line[ver_pos:ver_end] if ver_end is not None else line[ver_pos:]).strip()
            source = ""
            if src_pos > 0 and len(line) > src_pos:
                source = (line[src_pos:src_end] if src_end is not None else line[src_pos:]).strip()
            info = line[info_pos:].strip() if info_pos > 0 and len(line) > info_pos else ""
            if not name or not is_valid_scoop_id(name):
                continue
            candidate_id = f"{source}/{name}" if source and is_valid_scoop_id(f"{source}/{name}") else name
            valid_id = candidate_id if is_valid_scoop_id(candidate_id) else ""
            scope = "machine" if "global" in info.casefold() else "user"
            records.append(
                PackageRecord(
                    id=f"scoop:{valid_id or name}",
                    name=name,
                    provider="scoop",
                    scope=scope,
                    version=version,
                    scoop_id=valid_id,
                    source=f"scoop:{source}" if source else "scoop",
                    quiet_uninstall_supported=bool(valid_id),
                )
            )
        return records

    # Legacy format:
    #   Installed apps:
    #     7zip 24.08
    #     git 2.47.0 [main]
    legacy_re = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._+\-]*)\s+(\S+)(?:\s+\[([A-Za-z0-9._+\-]+)\])?(.*)$")
    in_list = False
    for line in lines:
        low = line.strip().casefold()
        if low.startswith("installed apps"):
            in_list = True
            continue
        if not in_list and line == lines[0]:
            # Allow headerless legacy output too.
            in_list = True
        if not in_list:
            continue
        match = legacy_re.match(line)
        if not match:
            continue
        name, version, source, trailing = match.group(1), match.group(2), (match.group(3) or ""), (match.group(4) or "")
        if not is_valid_scoop_id(name):
            continue
        candidate_id = f"{source}/{name}" if source and is_valid_scoop_id(f"{source}/{name}") else name
        valid_id = candidate_id if is_valid_scoop_id(candidate_id) else ""
        scope = "machine" if "global" in trailing.casefold() else "user"
        records.append(
            PackageRecord(
                id=f"scoop:{valid_id or name}",
                name=name,
                provider="scoop",
                scope=scope,
                version=version,
                scoop_id=valid_id,
                source=f"scoop:{source}" if source else "scoop",
                quiet_uninstall_supported=bool(valid_id),
            )
        )
    return records


def _windows_scoop_provider(timeout: float = 20.0) -> ProviderResult:
    if sys.platform != "win32":
        return ProviderResult(provider="scoop", available=False, complete=False, error="windows_only")
    scoop_bin = _find_scoop_binary()
    if not scoop_bin:
        return ProviderResult(provider="scoop", available=False, complete=False, error="scoop_not_installed")
    argv = _build_scoop_argv(scoop_bin, ["list"])
    if not argv:
        return ProviderResult(provider="scoop", available=False, complete=False, error="powershell_not_found")
    res = _default_dispatch(argv, {}, timeout, stdout_limit=2_000_000)
    if res.timed_out:
        return ProviderResult(provider="scoop", available=True, complete=False, source="scoop", error="scoop_timeout")
    if not res.ok:
        return ProviderResult(
            provider="scoop",
            available=True,
            complete=False,
            source="scoop",
            error=res.error or res.stderr.strip() or f"exit_{res.returncode}",
        )
    records = _parse_scoop_list_output(res.stdout)
    return ProviderResult(
        provider="scoop",
        available=True,
        packages=tuple(records),
        source="scoop",
        complete=True,
    )


def default_providers(
    *,
    include_winget: bool = True,
    include_appx: bool = True,
    include_scoop: bool = True,
) -> dict[str, ProviderFn]:
    if sys.platform == "win32":
        providers: dict[str, ProviderFn] = {"registry": _windows_registry_provider}
        if include_winget:
            providers["winget"] = _windows_winget_provider
        if include_appx:
            providers["appx"] = _windows_appx_provider
        if include_scoop:
            providers["scoop"] = _windows_scoop_provider
        return providers
    return {"system": _posix_inventory_provider}


# --------------------------------------------------------------------------- #
# Deduplication, inventory, resolution, preview
# --------------------------------------------------------------------------- #


def _dedupe_packages(packages: Sequence[PackageRecord]) -> list[PackageRecord]:
    """Deduplicate identical entries while preserving distinct editions/scopes/arches."""
    seen: set[tuple[str, str, str, str, str, str]] = set()
    out: list[PackageRecord] = []
    for pkg in packages:
        key = (
            pkg.provider,
            pkg.scope,
            pkg.architecture,
            pkg.name.casefold(),
            pkg.version.casefold(),
            pkg.id.casefold(),
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(pkg)
    out.sort(key=lambda p: (p.name.casefold(), p.provider, p.scope, p.architecture, p.version))
    return out


def inventory_packages(
    *,
    limit: int = 200,
    offset: int = 0,
    query: str = "",
    providers: Optional[Mapping[str, ProviderFn]] = None,
    source_names: Optional[Sequence[str]] = None,
    include_winget: bool = True,
    include_appx: bool = True,
    include_scoop: bool = True,
) -> dict[str, Any]:
    """Query one or more inventory providers with honest pagination and completeness."""
    limit = max(1, min(int(limit or 200), 1000))
    offset = max(0, int(offset or 0))
    active = dict(providers) if providers is not None else default_providers(
        include_winget=include_winget,
        include_appx=include_appx,
        include_scoop=include_scoop,
    )
    if source_names is not None:
        wanted = {s.casefold() for s in source_names}
        active = {k: v for k, v in active.items() if k.casefold() in wanted}

    all_records: list[PackageRecord] = []
    sources_searched: list[str] = []
    sources_failed: list[dict[str, str]] = []
    provider_meta: list[dict[str, Any]] = []
    any_available = False

    for name, fn in active.items():
        try:
            res = fn()
        except Exception as exc:  # noqa: BLE001
            res = ProviderResult(provider=name, available=False, complete=False, error=str(exc))
        provider_meta.append(res.to_meta())
        if res.available:
            any_available = True
            sources_searched.append(res.provider)
            all_records.extend(res.packages)
            if not res.complete:
                sources_failed.append({"provider": res.provider, "error": res.error or "incomplete"})
        else:
            sources_failed.append({"provider": res.provider, "error": res.error or "unavailable"})

    deduped = _dedupe_packages(all_records)
    q_raw = str(query or "").strip().casefold()
    q = _norm_text(query)
    if q or q_raw:
        deduped = [
            pkg
            for pkg in deduped
            if (q and q in _norm_text(pkg.name))
            or (q_raw and q_raw in pkg.id.casefold())
            or (q_raw and q_raw in pkg.winget_id.casefold())
            or (q_raw and q_raw in pkg.scoop_id.casefold())
            or (q_raw and q_raw in pkg.package_full_name.casefold())
            or (q_raw and q_raw in pkg.product_code.casefold())
            or (q and q in _norm_text(pkg.publisher))
        ]

    total_count = len(deduped)
    page = deduped[offset : offset + limit]
    truncated = (offset + len(page)) < total_count
    # Complete means every requested source succeeded cleanly AND no pagination truncation hid rows.
    # For filtered queries or explicit pagination, callers inspect `sources_failed` + `truncated`.
    complete = any_available and not sources_failed and not truncated

    return {
        "available": any_available,
        "source": ",".join(sources_searched) if sources_searched else platform.system(),
        "sources_searched": sources_searched,
        "sources_failed": sources_failed,
        "providers": provider_meta,
        "complete": complete,
        "truncated": truncated,
        "total_count": total_count,
        "offset": offset,
        "limit": limit,
        "count": len(page),
        "query": str(query or "").strip(),
        "apps": [p.to_dict() for p in page],
    }


def _score_package_match(pkg: PackageRecord, query: str) -> tuple[str, float]:
    """Return ``(match_kind, score)`` where ``match_kind`` is exact | prefix | token | fuzzy | none."""
    raw_q = str(query or "").strip()
    if not raw_q:
        return "none", 0.0
    q_low = raw_q.casefold()
    # Exact identifier matches first.
    if q_low in {
        pkg.id.casefold(),
        pkg.winget_id.casefold(),
        pkg.scoop_id.casefold(),
        pkg.package_full_name.casefold(),
        pkg.product_code.casefold(),
    } and q_low:
        return "exact", 1.0

    q_norm, q_toks = _query_tokens(raw_q)
    name_norm = _norm_text(pkg.name)
    if not q_norm or not name_norm:
        return "none", 0.0
    if name_norm == q_norm or pkg.name.casefold() == q_low:
        return "exact", 1.0

    if name_norm.startswith(q_norm + " ") or (len(q_norm) >= 3 and name_norm.startswith(q_norm)):
        return "prefix", 0.90

    name_toks = set(name_norm.split())
    if q_toks and all(t in name_toks for t in q_toks):
        overlap = len(q_toks) / max(1, len(name_toks))
        return "token", round(0.78 + 0.16 * overlap, 4)

    ratio = difflib.SequenceMatcher(None, q_norm, name_norm).ratio()
    if ratio >= _CANDIDATE_SCORE_THRESHOLD:
        return "fuzzy", round(ratio, 4)
    return "none", round(ratio, 4)


def _enrich_with_cross_provider(
    pkg: PackageRecord,
    all_records: Sequence[PackageRecord],
) -> PackageRecord:
    """If a registry package has no typed removal method, check winget/appx records for an exact match."""
    if pkg.removal_method != "none":
        return pkg
    pkg_name_norm = _norm_text(pkg.name)
    for other in all_records:
        if other.provider == pkg.provider or other.removal_method == "none":
            continue
        if _norm_text(other.name) == pkg_name_norm:
            if other.version and pkg.version and other.version != pkg.version:
                continue
            return PackageRecord(
                id=pkg.id,
                name=pkg.name,
                provider=pkg.provider,
                scope=pkg.scope,
                publisher=pkg.publisher or other.publisher,
                version=pkg.version or other.version,
                architecture=pkg.architecture if pkg.architecture != "unknown" else other.architecture,
                install_location=pkg.install_location,
                product_code=pkg.product_code or other.product_code,
                winget_id=pkg.winget_id or other.winget_id,
                scoop_id=pkg.scoop_id or other.scoop_id,
                package_full_name=pkg.package_full_name or other.package_full_name,
                source=pkg.source,
                has_uninstall_string=pkg.has_uninstall_string,
                quiet_uninstall_supported=pkg.quiet_uninstall_supported or other.quiet_uninstall_supported,
                non_removable=pkg.non_removable,
            )
    return pkg


def _collapse_same_install_across_providers(records: Sequence[PackageRecord]) -> list[PackageRecord]:
    """Merge identical registry+winget records into a single logical package for exact-match detection."""
    by_logical: dict[tuple[str, str], PackageRecord] = {}
    for pkg in records:
        key = (_norm_text(pkg.name), pkg.version.casefold())
        existing = by_logical.get(key)
        if existing is None:
            by_logical[key] = pkg
            continue
        # Preserve ambiguity when scopes or architectures or publishers genuinely differ!
        if (
            existing.scope != "unknown"
            and pkg.scope != "unknown"
            and existing.scope != pkg.scope
        ) or (
            existing.architecture != "unknown"
            and pkg.architecture != "unknown"
            and existing.architecture != pkg.architecture
        ) or (
            existing.publisher
            and pkg.publisher
            and existing.publisher.casefold() != pkg.publisher.casefold()
        ):
            by_logical[(_norm_text(pkg.name) + f"#{pkg.id}", pkg.version.casefold())] = pkg
            continue
        # Same logical app seen by two providers: keep the one with richer removal/metadata.
        if existing.removal_method == "none" and pkg.removal_method != "none":
            by_logical[key] = PackageRecord(
                id=existing.id,
                name=existing.name,
                provider=existing.provider,
                scope=existing.scope if existing.scope != "unknown" else pkg.scope,
                publisher=existing.publisher or pkg.publisher,
                version=existing.version or pkg.version,
                architecture=existing.architecture if existing.architecture != "unknown" else pkg.architecture,
                install_location=existing.install_location or pkg.install_location,
                product_code=existing.product_code or pkg.product_code,
                winget_id=existing.winget_id or pkg.winget_id,
                scoop_id=existing.scoop_id or pkg.scoop_id,
                package_full_name=existing.package_full_name or pkg.package_full_name,
                source=f"{existing.source}+{pkg.source}" if pkg.source and pkg.source not in existing.source else existing.source,
                has_uninstall_string=existing.has_uninstall_string or pkg.has_uninstall_string,
                quiet_uninstall_supported=existing.quiet_uninstall_supported or pkg.quiet_uninstall_supported,
                non_removable=existing.non_removable or pkg.non_removable,
            )
    return list(by_logical.values())


def resolve_package(
    query: str,
    *,
    providers: Optional[Mapping[str, ProviderFn]] = None,
    include_winget: bool = True,
    include_appx: bool = True,
    include_scoop: bool = True,
) -> dict[str, Any]:
    """Resolve an application name/id against live inventory without fuzzy auto-mutation."""
    q = str(query or "").strip()
    if not q:
        return {
            "status": "invalid_query",
            "query": "",
            "exact_match": None,
            "candidates": [],
            "complete": False,
            "sources_searched": [],
            "sources_failed": [],
        }

    inv = inventory_packages(
        limit=1000,
        offset=0,
        providers=providers,
        include_winget=include_winget,
        include_appx=include_appx,
        include_scoop=include_scoop,
    )
    records = [
        PackageRecord(
            id=row["id"],
            name=row["name"],
            provider=row["provider"],
            scope=row.get("scope", "unknown"),
            publisher=row.get("publisher", ""),
            version=row.get("version", ""),
            architecture=row.get("architecture", "unknown"),
            install_location=row.get("install_location", ""),
            product_code=row.get("product_code", ""),
            winget_id=row.get("winget_id", ""),
            scoop_id=row.get("scoop_id", ""),
            package_full_name=row.get("package_full_name", ""),
            source=row.get("source", ""),
            has_uninstall_string=bool(row.get("has_uninstall_string")),
            quiet_uninstall_supported=bool(row.get("quiet_uninstall_supported")),
            non_removable=bool(row.get("non_removable")),
        )
        for row in inv["apps"]
    ]
    # Enrich registry records from sibling providers before matching.
    exact_hits: list[tuple[float, PackageRecord]] = []
    candidate_hits: list[tuple[float, str, PackageRecord]] = []
    for pkg in records:
        kind, score = _score_package_match(pkg, q)
        if kind == "exact":
            exact_hits.append((score, _enrich_with_cross_provider(pkg, records)))
        elif kind != "none":
            candidate_hits.append((score, kind, _enrich_with_cross_provider(pkg, records)))

    if exact_hits:
        collapsed = _collapse_same_install_across_providers([p for _, p in exact_hits])
        if len(collapsed) == 1:
            return {
                "status": "exact",
                "query": q,
                "exact_match": collapsed[0].to_dict(),
                "candidates": [collapsed[0].to_dict()],
                "complete": inv["complete"],
                "sources_searched": inv["sources_searched"],
                "sources_failed": inv["sources_failed"],
            }
        return {
            "status": "ambiguous",
            "query": q,
            "exact_match": None,
            "candidates": [p.to_dict() for p in collapsed],
            "complete": inv["complete"],
            "sources_searched": inv["sources_searched"],
            "sources_failed": inv["sources_failed"],
            "reason": "multiple_exact_matches",
        }

    if candidate_hits:
        candidate_hits.sort(key=lambda item: (-item[0], item[2].name.casefold()))
        collapsed = _collapse_same_install_across_providers([p for _, _, p in candidate_hits])
        return {
            "status": "ambiguous",
            "query": q,
            "exact_match": None,
            "candidates": [p.to_dict() for p in collapsed[:10]],
            "complete": inv["complete"],
            "sources_searched": inv["sources_searched"],
            "sources_failed": inv["sources_failed"],
            "reason": "no_exact_match_similar_candidates",
        }

    status = "not_found" if inv["complete"] else "incomplete"
    return {
        "status": status,
        "query": q,
        "exact_match": None,
        "candidates": [],
        "complete": inv["complete"],
        "sources_searched": inv["sources_searched"],
        "sources_failed": inv["sources_failed"],
        "reason": "" if inv["complete"] else "inventory_incomplete",
    }


def _matching_running_windows(pkg: Mapping[str, Any], running_windows_fn: Optional[RunningWindowsFn]) -> list[dict[str, Any]]:
    fn = running_windows_fn or system_ops.running_windows
    try:
        data = fn(100)
    except Exception:  # noqa: BLE001
        return []
    windows = data.get("windows") if isinstance(data, Mapping) else None
    if not isinstance(windows, list):
        return []
    name_norm = _norm_text(str(pkg.get("name") or ""))
    install_loc = str(pkg.get("install_location") or "").casefold()
    matched: list[dict[str, Any]] = []
    for win in windows:
        if not isinstance(win, Mapping):
            continue
        title = str(win.get("title") or "")
        proc = str(win.get("process") or win.get("name") or "")
        exe = str(win.get("exe") or win.get("path") or "")
        hay = f"{title} {proc}".casefold()
        if (name_norm and name_norm in _norm_text(hay)) or (install_loc and exe and exe.casefold().startswith(install_loc)):
            matched.append({"title": title, "process": proc, "pid": win.get("pid")})
    return matched


def preview_package_action(
    action: str,
    package_id: str = "",
    *,
    query: str = "",
    providers: Optional[Mapping[str, ProviderFn]] = None,
    running_windows_fn: Optional[RunningWindowsFn] = None,
) -> dict[str, Any]:
    """Build a side-effect-free typed package action plan.

    Supports install, upgrade, and uninstall previews without dispatching a command.
    """
    normalized = str(action or "").strip().casefold()
    if normalized not in {"install", "upgrade", "uninstall"}:
        return {
            "ok": False,
            "status": "invalid_action",
            "dry_run": True,
            "changed": False,
            "reason": "unsupported_package_action",
        }

    if normalized == "uninstall":
        search = str(query or package_id or "").strip()
        if not search:
            return {
                "ok": False,
                "status": "invalid_query",
                "dry_run": True,
                "changed": False,
                "reason": "package_query_required",
            }
        preview = preview_uninstall(
            search,
            providers=providers,
            running_windows_fn=running_windows_fn,
        )
        return {
            "ok": True,
            "status": "dry_run",
            "dry_run": True,
            "changed": False,
            "action": normalized,
            "plan": preview,
        }

    wid = str(package_id or "").strip()
    if not is_valid_winget_id(wid):
        return {
            "ok": False,
            "status": "invalid_query",
            "dry_run": True,
            "changed": False,
            "action": normalized,
            "reason": "invalid_winget_id",
        }

    winget_bin = shutil.which("winget") or "winget"
    argv = [
        winget_bin,
        normalized,
        "--exact",
        "--id",
        wid,
        "--source",
        "winget",
        "--accept-source-agreements",
        "--accept-package-agreements",
    ]
    return {
        "ok": True,
        "status": "dry_run",
        "dry_run": True,
        "changed": False,
        "action": normalized,
        "package_id": wid,
        "argv": argv,
    }


def preview_uninstall(
    query: str,
    *,
    providers: Optional[Mapping[str, ProviderFn]] = None,
    running_windows_fn: Optional[RunningWindowsFn] = None,
    include_winget: bool = True,
    include_appx: bool = True,
    include_scoop: bool = True,
) -> dict[str, Any]:
    """Produce a safe, side-effect-free uninstall preview for an application query."""
    resolved = resolve_package(
        query,
        providers=providers,
        include_winget=include_winget,
        include_appx=include_appx,
        include_scoop=include_scoop,
    )
    if resolved["status"] != "exact" or not resolved.get("exact_match"):
        return {
            **resolved,
            "can_uninstall_safely": False,
            "removal_method": "none",
            "running_windows": [],
            "data_impact": "No change proposed until a unique package is resolved.",
            "restart_possible": False,
            "blocked_reason": resolved.get("reason") or resolved["status"],
        }

    pkg = resolved["exact_match"]
    method = str(pkg.get("removal_method") or "none")
    running = _matching_running_windows(pkg, running_windows_fn)
    can_uninstall = method in {"winget", "scoop", "msiexec", "appx"} and not pkg.get("non_removable")
    blocked_reason = ""
    if pkg.get("non_removable"):
        blocked_reason = "package_marked_non_removable"
    elif method == "none":
        blocked_reason = "unsupported_provider_method"

    return {
        "status": "ready" if can_uninstall else "blocked",
        "query": resolved["query"],
        "package": pkg,
        "exact_match": pkg,
        "candidates": [pkg],
        "complete": resolved["complete"],
        "sources_searched": resolved["sources_searched"],
        "sources_failed": resolved["sources_failed"],
        "removal_method": method,
        "can_uninstall_safely": can_uninstall,
        "running_windows": running,
        "data_impact": "Preserves user profile data by default unless the vendor uninstaller removes it.",
        "restart_possible": method in {"msiexec", "winget"},
        "blocked_reason": blocked_reason,
    }


# --------------------------------------------------------------------------- #
# Typed safe uninstall execution + dual-source verification
# --------------------------------------------------------------------------- #


def _build_uninstall_command(pkg: Mapping[str, Any]) -> tuple[str, list[str], dict[str, str], str]:
    """Return ``(method, argv, extra_env, error)``. Never uses shell=True or UninstallString."""
    if pkg.get("non_removable"):
        return "none", [], {}, "package_marked_non_removable"
    method = str(pkg.get("removal_method") or "none")
    if method == "winget":
        wid = str(pkg.get("winget_id") or "").strip()
        if not is_valid_winget_id(wid):
            return "none", [], {}, "invalid_winget_id"
        winget_bin = shutil.which("winget") or "winget"
        return (
            "winget",
            [winget_bin, "uninstall", "--exact", "--id", wid, "--source", "winget", "--silent", "--accept-source-agreements"],
            {},
            "",
        )
    if method == "scoop":
        sid = str(pkg.get("scoop_id") or "").strip()
        if not is_valid_scoop_id(sid):
            return "none", [], {}, "invalid_scoop_id"
        scoop_bin = _find_scoop_binary() or "scoop"
        argv = _build_scoop_argv(scoop_bin, ["uninstall", sid])
        if not argv:
            return "none", [], {}, "powershell_not_found"
        return "scoop", argv, {}, ""
    if method == "msiexec":
        guid = str(pkg.get("product_code") or "").strip().upper()
        if not is_valid_msi_guid(guid):
            return "none", [], {}, "invalid_msi_product_code"
        return "msiexec", ["msiexec.exe", "/x", guid, "/qn", "/norestart"], {}, ""
    if method == "appx":
        full_name = str(pkg.get("package_full_name") or "").strip()
        if not is_valid_appx_fullname(full_name):
            return "none", [], {}, "invalid_appx_package_full_name"
        pwsh = shutil.which("pwsh") or shutil.which("powershell") or "powershell"
        # Pass the strictly validated PackageFullName via environment variable (no string interpolation).
        return (
            "appx",
            [
                pwsh,
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "Remove-AppxPackage -Package $env:JARVIS_APPX_PKG -ErrorAction Stop",
            ],
            {"JARVIS_APPX_PKG": full_name},
            "",
        )
    return "none", [], {}, "unsupported_provider_method"


def _package_still_present_in(pkg: Mapping[str, Any], records: Sequence[PackageRecord]) -> bool:
    target_id = str(pkg.get("id") or "").casefold()
    target_wid = str(pkg.get("winget_id") or "").casefold()
    target_sid = str(pkg.get("scoop_id") or "").casefold()
    target_appx = str(pkg.get("package_full_name") or "").casefold()
    target_guid = str(pkg.get("product_code") or "").casefold()
    target_name = _norm_text(str(pkg.get("name") or ""))
    target_ver = str(pkg.get("version") or "").casefold()
    target_scope = str(pkg.get("scope") or "unknown").casefold()
    target_arch = str(pkg.get("architecture") or "unknown").casefold()

    for rec in records:
        if target_id and rec.id.casefold() == target_id:
            return True
        if target_wid and rec.winget_id.casefold() == target_wid:
            return True
        if target_sid and rec.scoop_id.casefold() == target_sid:
            return True
        if target_appx and rec.package_full_name.casefold() == target_appx:
            return True
        if target_guid and rec.product_code.casefold() == target_guid:
            return True
        if target_name and _norm_text(rec.name) == target_name:
            # Don't conflate a different scope/arch/version with the removed package.
            if target_ver and rec.version and rec.version.casefold() != target_ver:
                continue
            if target_scope != "unknown" and rec.scope != "unknown" and rec.scope.casefold() != target_scope:
                continue
            if target_arch != "unknown" and rec.architecture != "unknown" and rec.architecture.casefold() != target_arch:
                continue
            return True
    return False


def verify_package_absence(
    pkg: Mapping[str, Any],
    *,
    providers: Optional[Mapping[str, ProviderFn]] = None,
    was_present_before: bool = True,
    pending_restart: bool = False,
) -> dict[str, Any]:
    """Re-query primary provider plus a second applicable inventory source."""
    active = dict(providers) if providers is not None else default_providers()
    primary = str(pkg.get("provider") or "")
    ordered_names: list[str] = []
    if primary and primary in active:
        ordered_names.append(primary)
    for name in active:
        if name not in ordered_names:
            ordered_names.append(name)

    checked: list[dict[str, Any]] = []
    present_in: list[str] = []
    absent_in: list[str] = []
    failed_sources: list[str] = []

    for name in ordered_names[:2]:
        try:
            res = active[name]()
        except Exception as exc:  # noqa: BLE001
            res = ProviderResult(provider=name, available=False, complete=False, error=str(exc))
        checked.append(res.to_meta())
        if not res.available or not res.complete:
            failed_sources.append(name)
            continue
        if _package_still_present_in(pkg, res.packages):
            present_in.append(name)
        else:
            absent_in.append(name)

    if pending_restart:
        return {
            "status": "pending_restart",
            "removed": False,
            "present_in": present_in,
            "absent_in": absent_in,
            "failed_sources": failed_sources,
            "sources_checked": checked,
            "verified_at": time.time(),
        }
    if present_in and absent_in:
        return {
            "status": "inconsistent_inventory",
            "removed": False,
            "present_in": present_in,
            "absent_in": absent_in,
            "failed_sources": failed_sources,
            "sources_checked": checked,
            "verified_at": time.time(),
        }
    if present_in:
        return {
            "status": "still_installed",
            "removed": False,
            "present_in": present_in,
            "absent_in": absent_in,
            "failed_sources": failed_sources,
            "sources_checked": checked,
            "verified_at": time.time(),
        }
    if failed_sources or not absent_in:
        return {
            "status": "unknown",
            "removed": False,
            "present_in": present_in,
            "absent_in": absent_in,
            "failed_sources": failed_sources,
            "sources_checked": checked,
            "verified_at": time.time(),
        }
    return {
        "status": "removed" if was_present_before else "already_absent",
        "removed": bool(was_present_before),
        "present_in": [],
        "absent_in": absent_in,
        "failed_sources": [],
        "sources_checked": checked,
        "verified_at": time.time(),
    }


def uninstall_package(
    query: str,
    *,
    expected_package_id: str = "",
    expected_version: str = "",
    expected_scope: str = "",
    providers: Optional[Mapping[str, ProviderFn]] = None,
    dispatch_fn: Optional[DispatchFn] = None,
    running_windows_fn: Optional[RunningWindowsFn] = None,
    cancelled: Optional[Callable[[], bool]] = None,
    timeout: float = 180.0,
) -> dict[str, Any]:
    """Execute a safe, validated, approval-bound uninstall and independently verify absence."""
    if cancelled and cancelled():
        return {"ok": False, "status": "cancelled", "removed": False, "reason": "cancelled_before_resolve"}

    preview = preview_uninstall(
        query,
        providers=providers,
        running_windows_fn=running_windows_fn,
    )
    if preview["status"] == "not_found" and preview.get("complete"):
        return {
            "ok": True,
            "status": "already_absent",
            "removed": False,
            "query": query,
            "changed": False,
            "reason": "package_not_installed",
            "sources_searched": preview["sources_searched"],
            "sources_failed": preview["sources_failed"],
        }
    if preview["status"] in {"ambiguous", "incomplete", "invalid_query"}:
        return {
            "ok": False,
            "status": preview["status"],
            "removed": False,
            "query": query,
            "candidates": preview.get("candidates", []),
            "reason": preview.get("blocked_reason") or preview["status"],
            "sources_searched": preview["sources_searched"],
            "sources_failed": preview["sources_failed"],
        }

    pkg = preview["package"]
    # Re-validate identity against any pre-approved binding.
    if expected_package_id and pkg["id"].casefold() != expected_package_id.casefold():
        return {
            "ok": False,
            "status": "blocked",
            "removed": False,
            "package": pkg,
            "reason": "target_identity_changed",
        }
    if expected_version and pkg.get("version", "") != expected_version:
        return {
            "ok": False,
            "status": "blocked",
            "removed": False,
            "package": pkg,
            "reason": "target_version_changed",
        }
    if expected_scope and pkg.get("scope", "") != expected_scope:
        return {
            "ok": False,
            "status": "blocked",
            "removed": False,
            "package": pkg,
            "reason": "target_scope_changed",
        }

    if not preview["can_uninstall_safely"]:
        return {
            "ok": False,
            "status": "blocked",
            "removed": False,
            "package": pkg,
            "running_windows": preview["running_windows"],
            "reason": preview["blocked_reason"] or "unsupported_provider_method",
        }

    method, argv, extra_env, err = _build_uninstall_command(pkg)
    if err or not argv:
        return {
            "ok": False,
            "status": "blocked",
            "removed": False,
            "package": pkg,
            "reason": err or "unsupported_provider_method",
        }

    if cancelled and cancelled():
        return {
            "ok": False,
            "status": "cancelled",
            "removed": False,
            "package": pkg,
            "reason": "cancelled_before_dispatch",
        }

    runner = dispatch_fn or _default_dispatch
    dispatched = runner(argv, extra_env, timeout)

    if dispatched.timed_out:
        return {
            "ok": False,
            "status": "unknown",
            "removed": False,
            "package": pkg,
            "removal_method": method,
            "reason": "provider_timeout_reconcile_required",
        }

    rc = dispatched.returncode
    if rc in {1602, 1223}:
        return {
            "ok": False,
            "status": "cancelled",
            "removed": False,
            "package": pkg,
            "removal_method": method,
            "returncode": rc,
            "reason": f"installer_cancelled_{rc}",
        }
    if rc == 1618:
        return {
            "ok": False,
            "status": "blocked",
            "removed": False,
            "package": pkg,
            "removal_method": method,
            "returncode": rc,
            "reason": "another_install_in_progress_1618",
        }

    pending_restart = rc == 3010
    if not dispatched.ok and not pending_restart:
        return {
            "ok": False,
            "status": "failed",
            "removed": False,
            "package": pkg,
            "removal_method": method,
            "returncode": rc,
            "reason": dispatched.error or f"provider_exit_{rc}",
            "stderr": dispatched.stderr[:500],
        }

    # Exit code 0 alone NEVER certifies removal: independently re-query two sources!
    verification = verify_package_absence(
        pkg,
        providers=providers,
        was_present_before=True,
        pending_restart=pending_restart,
    )
    v_status = verification["status"]
    return {
        "ok": v_status in {"removed", "pending_restart"},
        "status": v_status,
        "removed": v_status == "removed",
        "changed": v_status in {"removed", "pending_restart"},
        "pending_restart": v_status == "pending_restart",
        "package": pkg,
        "removal_method": method,
        "returncode": rc,
        "running_windows": preview["running_windows"],
        "verification": verification,
    }


# --------------------------------------------------------------------------- #
# Search, Scoop-first install with WinGet fallback, and CLI tool provisioning
# --------------------------------------------------------------------------- #


def _is_valid_search_query(query: str) -> bool:
    text = str(query or "").strip()
    if not text or len(text) > 128 or text.startswith("-"):
        return False
    return _SEARCH_QUERY_BAD_RE.search(text) is None


def _parse_scoop_search_output(output: str) -> list[dict[str, str]]:
    """Parse modern table and legacy bucket-grouped ``scoop search`` outputs."""
    clean = _ANSI_RE.sub("", str(output or ""))
    lines = [ln.rstrip("\r") for ln in clean.splitlines() if ln.strip()]
    if not lines:
        return []
    low_all = clean.casefold()
    if "no matches found" in low_all:
        return []

    results: list[dict[str, str]] = []
    header_idx = -1
    for i, line in enumerate(lines):
        if "Name" in line and "Version" in line:
            header_idx = i
            break

    if header_idx >= 0:
        header = lines[header_idx]
        name_pos = header.find("Name")
        ver_pos = header.find("Version", name_pos + 1)
        src_pos = header.find("Source", ver_pos + 1)
        bin_pos = header.find("Binaries", ver_pos + 1)
        if min(name_pos, ver_pos) < 0:
            return []
        ver_end_cands = [p for p in (src_pos, bin_pos) if p > ver_pos]
        ver_end = min(ver_end_cands) if ver_end_cands else None
        src_end = bin_pos if (src_pos > 0 and bin_pos > src_pos) else None
        for line in lines[header_idx + 1 :]:
            stripped = line.strip()
            if not stripped or set(stripped) <= {"-", " ", "\u2500"}:
                continue
            if len(line) <= ver_pos:
                continue
            name = line[name_pos:ver_pos].strip()
            version = (line[ver_pos:ver_end] if ver_end is not None else line[ver_pos:]).strip()
            bucket = ""
            if src_pos > 0 and len(line) > src_pos:
                bucket = (line[src_pos:src_end] if src_end is not None else line[src_pos:]).strip()
            if not name or not is_valid_scoop_id(name):
                continue
            pkg_id = f"{bucket}/{name}" if bucket and is_valid_scoop_id(f"{bucket}/{name}") else name
            results.append(
                {
                    "provider": "scoop",
                    "id": pkg_id,
                    "name": name,
                    "version": version,
                    "source": bucket,
                }
            )
        return results

    bucket_re = re.compile(r"^'([A-Za-z0-9._+\-]+)'\s+bucket:", re.IGNORECASE)
    item_re = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._+\-]*)\s*\(([^)]+)\)")
    current_bucket = ""
    for line in lines:
        bmatch = bucket_re.match(line.strip())
        if bmatch:
            current_bucket = bmatch.group(1)
            continue
        imatch = item_re.match(line)
        if not imatch:
            continue
        name, version = imatch.group(1), imatch.group(2).strip()
        if not is_valid_scoop_id(name):
            continue
        pkg_id = f"{current_bucket}/{name}" if current_bucket and is_valid_scoop_id(f"{current_bucket}/{name}") else name
        results.append(
            {
                "provider": "scoop",
                "id": pkg_id,
                "name": name,
                "version": version,
                "source": current_bucket,
            }
        )
    return results


def _parse_winget_search_table(output: str) -> list[dict[str, str]]:
    """Parse ``winget search`` column-aligned output."""
    clean = _ANSI_RE.sub("", str(output or ""))
    lines = [ln.rstrip("\r") for ln in clean.splitlines() if ln.strip()]
    header_idx = -1
    for i, line in enumerate(lines):
        if "Name" in line and "Id" in line and "Version" in line:
            header_idx = i
            break
    if header_idx < 0:
        return []
    header = lines[header_idx]
    name_pos = header.find("Name")
    id_pos = header.find("Id", name_pos + 1)
    ver_pos = header.find("Version", id_pos + 1)
    match_pos = header.find("Match", ver_pos + 1)
    src_pos = header.find("Source", ver_pos + 1)
    if min(name_pos, id_pos, ver_pos) < 0:
        return []
    ver_end_cands = [p for p in (match_pos, src_pos) if p > ver_pos]
    ver_end = min(ver_end_cands) if ver_end_cands else None
    results: list[dict[str, str]] = []
    for line in lines[header_idx + 1 :]:
        stripped = line.strip()
        if not stripped or set(stripped) <= {"-", " ", "\u2500"}:
            continue
        if len(line) <= id_pos:
            continue
        name = line[name_pos:id_pos].strip()
        wid = line[id_pos:ver_pos].strip()
        version = (line[ver_pos:ver_end] if ver_end is not None else line[ver_pos:]).strip()
        source = line[src_pos:].strip() if src_pos > 0 and len(line) > src_pos else ""
        if not name or not wid:
            continue
        results.append(
            {
                "provider": "winget",
                "id": wid,
                "name": name,
                "version": version,
                "source": source or "winget",
            }
        )
    return results


def search_package(
    query: str,
    *,
    provider: str = "auto",
    timeout: float = 25.0,
    runner: Optional[DispatchFn] = None,
) -> dict[str, Any]:
    """Search Scoop and/or WinGet using ``shell=False`` argument lists."""
    q = str(query or "").strip()
    prov = str(provider or "auto").strip().casefold()
    if prov not in {"auto", "scoop", "winget"}:
        return {
            "ok": False,
            "query": q,
            "provider": prov,
            "results": [],
            "count": 0,
            "sources_searched": [],
            "sources_failed": [],
            "error": "invalid_provider",
        }
    if not _is_valid_search_query(q):
        return {
            "ok": False,
            "query": q,
            "provider": prov,
            "results": [],
            "count": 0,
            "sources_searched": [],
            "sources_failed": [],
            "error": "invalid_query",
        }

    dispatch = runner or _default_dispatch
    targets = ["scoop", "winget"] if prov == "auto" else [prov]
    results: list[dict[str, str]] = []
    sources_searched: list[str] = []
    sources_failed: list[dict[str, str]] = []

    for target in targets:
        if target == "scoop":
            scoop_bin = _find_scoop_binary()
            if not scoop_bin:
                sources_failed.append({"provider": "scoop", "error": "scoop_not_installed"})
                continue
            argv = _build_scoop_argv(scoop_bin, ["search", q])
            if not argv:
                sources_failed.append({"provider": "scoop", "error": "powershell_not_found"})
                continue
            res = dispatch(argv, {}, timeout)
            if res.timed_out:
                sources_failed.append({"provider": "scoop", "error": "scoop_timeout"})
                continue
            if not res.ok:
                # Scoop may return non-zero when no matches are found.
                if "no matches found" in (res.stdout + "\n" + res.stderr).casefold():
                    sources_searched.append("scoop")
                    continue
                sources_failed.append(
                    {"provider": "scoop", "error": res.error or res.stderr.strip() or f"exit_{res.returncode}"}
                )
                continue
            sources_searched.append("scoop")
            results.extend(_parse_scoop_search_output(res.stdout))
        elif target == "winget":
            winget_bin = shutil.which("winget")
            if not winget_bin:
                sources_failed.append({"provider": "winget", "error": "winget_not_installed"})
                continue
            argv = [winget_bin, "search", q, "--accept-source-agreements"]
            res = dispatch(argv, {}, timeout)
            if res.timed_out:
                sources_failed.append({"provider": "winget", "error": "winget_timeout"})
                continue
            if not res.ok:
                if "no package found" in (res.stdout + "\n" + res.stderr).casefold():
                    sources_searched.append("winget")
                    continue
                sources_failed.append(
                    {"provider": "winget", "error": res.error or res.stderr.strip() or f"exit_{res.returncode}"}
                )
                continue
            sources_searched.append("winget")
            results.extend(_parse_winget_search_table(res.stdout))

    ok = bool(sources_searched)
    error = ""
    if not ok:
        error = sources_failed[0]["error"] if sources_failed else "no_provider_available"
    return {
        "ok": ok,
        "query": q,
        "provider": prov,
        "results": results,
        "count": len(results),
        "sources_searched": sources_searched,
        "sources_failed": sources_failed,
        "error": error,
    }


def install_package(
    package_id: str,
    *,
    prefer: str = "scoop",
    timeout: float = 180.0,
    runner: Optional[DispatchFn] = None,
) -> dict[str, Any]:
    """Install a validated package: user-space Scoop first, then WinGet fallback.

    Always invokes ``shell=False`` argv lists and validates identifiers strictly.
    """
    pkg_id = str(package_id or "").strip()
    pref = str(prefer or "scoop").strip().casefold()
    if pref not in {"scoop", "winget", "auto"}:
        return {
            "ok": False,
            "provider": "",
            "package_id": pkg_id,
            "attempted": [],
            "error": "invalid_prefer_provider",
            "stdout": "",
            "stderr": "",
        }

    scoop_valid = is_valid_scoop_id(pkg_id)
    winget_valid = is_valid_winget_id(pkg_id)
    if not scoop_valid and not winget_valid:
        return {
            "ok": False,
            "provider": "",
            "package_id": pkg_id,
            "attempted": [],
            "error": "invalid_package_id",
            "stdout": "",
            "stderr": "",
        }

    dispatch = runner or _default_dispatch
    order = ["winget", "scoop"] if pref == "winget" else ["scoop", "winget"]
    attempted: list[dict[str, Any]] = []
    last_error = ""
    last_stdout = ""
    last_stderr = ""

    for provider in order:
        if provider == "scoop":
            if not scoop_valid:
                continue
            scoop_bin = _find_scoop_binary()
            if not scoop_bin:
                attempted.append(
                    {"provider": "scoop", "available": False, "ok": False, "error": "scoop_not_installed"}
                )
                last_error = "scoop_not_installed"
                continue
            argv = _build_scoop_argv(scoop_bin, ["install", pkg_id])
            if not argv:
                attempted.append(
                    {"provider": "scoop", "available": False, "ok": False, "error": "powershell_not_found"}
                )
                last_error = "powershell_not_found"
                continue
            res = dispatch(argv, {}, timeout)
            attempt_err = "provider_timeout" if res.timed_out else (res.error or ("" if res.ok else f"exit_{res.returncode}"))
            attempted.append(
                {
                    "provider": "scoop",
                    "available": True,
                    "ok": bool(res.ok),
                    "returncode": res.returncode,
                    "timed_out": res.timed_out,
                    "error": attempt_err,
                }
            )
            last_stdout = res.stdout
            last_stderr = res.stderr
            if res.ok:
                return {
                    "ok": True,
                    "provider": "scoop",
                    "package_id": pkg_id,
                    "attempted": attempted,
                    "error": "",
                    "stdout": res.stdout,
                    "stderr": res.stderr,
                }
            last_error = attempt_err or "scoop_install_failed"

        elif provider == "winget":
            if not winget_valid:
                continue
            winget_bin = shutil.which("winget")
            if not winget_bin:
                attempted.append(
                    {"provider": "winget", "available": False, "ok": False, "error": "winget_not_installed"}
                )
                last_error = "winget_not_installed"
                continue
            argv = [
                winget_bin,
                "install",
                "--exact",
                "--id",
                pkg_id,
                "--silent",
                "--accept-package-agreements",
                "--accept-source-agreements",
            ]
            res = dispatch(argv, {}, timeout)
            attempt_err = "provider_timeout" if res.timed_out else (res.error or ("" if res.ok else f"exit_{res.returncode}"))
            attempted.append(
                {
                    "provider": "winget",
                    "available": True,
                    "ok": bool(res.ok),
                    "returncode": res.returncode,
                    "timed_out": res.timed_out,
                    "error": attempt_err,
                }
            )
            last_stdout = res.stdout
            last_stderr = res.stderr
            if res.ok:
                return {
                    "ok": True,
                    "provider": "winget",
                    "package_id": pkg_id,
                    "attempted": attempted,
                    "error": "",
                    "stdout": res.stdout,
                    "stderr": res.stderr,
                }
            last_error = attempt_err or "winget_install_failed"

    return {
        "ok": False,
        "provider": "",
        "package_id": pkg_id,
        "attempted": attempted,
        "error": last_error or "no_provider_available",
        "stdout": last_stdout,
        "stderr": last_stderr,
    }


def ensure_cli_tool(
    tool_name: str,
    *,
    package_map: dict[str, str] | None = None,
    runner: Optional[DispatchFn] = None,
) -> dict[str, Any]:
    """Ensure a CLI tool is available on PATH, installing via ``install_package`` if absent."""
    name = str(tool_name or "").strip()
    if not name or name.startswith("-") or not _CLI_TOOL_RE.fullmatch(name):
        return {
            "ok": False,
            "already_installed": False,
            "tool": name,
            "path": "",
            "provider": "",
            "package_id": "",
            "attempted": [],
            "error": "invalid_tool_name",
            "stdout": "",
            "stderr": "",
        }

    existing = shutil.which(name)
    if existing:
        return {
            "ok": True,
            "already_installed": True,
            "tool": name,
            "path": existing,
            "provider": "",
            "package_id": name,
            "attempted": [],
            "error": "",
            "stdout": "",
            "stderr": "",
        }

    pkg_id = name
    if package_map:
        pkg_id = package_map.get(name) or package_map.get(name.casefold()) or name

    res = install_package(pkg_id, runner=runner)
    resolved_path = shutil.which(name) or "" if res.get("ok") else ""
    return {
        **res,
        "already_installed": False,
        "tool": name,
        "path": resolved_path,
    }

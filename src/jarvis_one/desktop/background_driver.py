"""App-scoped background window enumeration & zero-focus-steal UIA driver (Phase F).

Enumerates top-level windows across all Windows virtual desktops (`hwnd`, `pid`,
`process_name`, `title`, `is_elevated`, `desktop_id`, `bounds`) and dispatches
silent UIA patterns (`InvokePattern`, `ValuePattern`, `TogglePattern`,
`SelectionItemPattern`, `ScrollPattern`) with `raise_window=False` by default.
"""

from __future__ import annotations

import ctypes
import os
import uuid
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any, Optional

IS_WINDOWS = os.name == "nt"

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_TOKEN_QUERY = 0x0008
_TOKEN_ELEVATION = 20

_CLSID_VDM = "{AA509086-5CA9-4C25-8F95-589D3C07B48A}"
_IID_IVDM = "{A5CD92FF-29BE-454C-8D04-D82879FB3F1B}"


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_str(cls, s: str) -> "_GUID":
        g = cls()
        ctypes.memmove(ctypes.byref(g), uuid.UUID(s).bytes_le, 16)
        return g

    def to_str(self) -> str:
        raw = ctypes.string_at(ctypes.byref(self), 16)
        return str(uuid.UUID(bytes_le=raw))


class _TOKEN_ELEVATION_STRUCT(ctypes.Structure):
    _fields_ = [("TokenIsElevated", wintypes.DWORD)]


@dataclass(frozen=True)
class AppWindowInfo:
    hwnd: int
    pid: int
    process_name: str
    title: str
    is_elevated: bool
    desktop_id: str
    bounds: tuple[int, int, int, int]  # (left, top, right, bottom)
    is_foreground: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "hwnd": self.hwnd,
            "pid": self.pid,
            "process_name": self.process_name,
            "title": self.title,
            "is_elevated": self.is_elevated,
            "desktop_id": self.desktop_id,
            "bounds": list(self.bounds),
            "is_foreground": self.is_foreground,
        }


def is_process_elevated(pid: int) -> bool:
    """Return True if the process with `pid` holds an elevated Admin token."""
    if not IS_WINDOWS or not pid:
        return False
    kernel32 = ctypes.windll.kernel32
    advapi32 = ctypes.windll.advapi32
    h_proc = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h_proc:
        # Access denied when querying a higher-integrity process is a strong elevation indicator.
        return int(kernel32.GetLastError()) == 5
    try:
        h_tok = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(h_proc, _TOKEN_QUERY, ctypes.byref(h_tok)):
            return int(kernel32.GetLastError()) == 5
        try:
            elev = _TOKEN_ELEVATION_STRUCT()
            ret_len = wintypes.DWORD(0)
            ok = advapi32.GetTokenInformation(
                h_tok, _TOKEN_ELEVATION, ctypes.byref(elev), ctypes.sizeof(elev), ctypes.byref(ret_len)
            )
            return bool(ok and elev.TokenIsElevated)
        finally:
            kernel32.CloseHandle(h_tok)
    finally:
        kernel32.CloseHandle(h_proc)


def is_current_process_elevated() -> bool:
    if not IS_WINDOWS:
        return False
    return is_process_elevated(int(os.getpid()))


def get_window_pid(hwnd: int) -> int:
    if not IS_WINDOWS or not hwnd:
        return 0
    try:
        import win32process  # noqa: PLC0415

        _, pid = win32process.GetWindowThreadProcessId(int(hwnd))
        return int(pid or 0)
    except Exception:  # noqa: BLE001
        return 0


def get_process_name(pid: int) -> str:
    if not IS_WINDOWS or not pid:
        return ""
    kernel32 = ctypes.windll.kernel32
    h_proc = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h_proc:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = ctypes.c_ulong(len(buf))
        if kernel32.QueryFullProcessImageNameW(h_proc, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
        return ""
    finally:
        kernel32.CloseHandle(h_proc)


def _create_vdm() -> ctypes.c_void_p:
    if not IS_WINDOWS:
        return ctypes.c_void_p()
    try:
        ole32 = ctypes.windll.ole32
        ole32.CoInitializeEx(None, 0x2)
        clsid = _GUID.from_str(_CLSID_VDM)
        iid = _GUID.from_str(_IID_IVDM)
        p_vdm = ctypes.c_void_p()
        hr = ole32.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(iid), ctypes.byref(p_vdm))
        return p_vdm if hr == 0 else ctypes.c_void_p()
    except Exception:  # noqa: BLE001
        return ctypes.c_void_p()


def _vdm_get_desktop_id(p_vdm: ctypes.c_void_p, hwnd: int) -> str:
    if not p_vdm or not p_vdm.value:
        return "default"
    try:
        vtbl = ctypes.cast(p_vdm, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        # IVirtualDesktopManager: 0..2 IUnknown, 3 IsWindowOnCurrentVirtualDesktop, 4 GetWindowDesktopId
        fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wintypes.HWND, ctypes.POINTER(_GUID))(vtbl[4])
        gid = _GUID()
        if fn(p_vdm, wintypes.HWND(hwnd), ctypes.byref(gid)) == 0:
            s = gid.to_str()
            return s if s != "00000000-0000-0000-0000-000000000000" else "default"
    except Exception:  # noqa: BLE001
        pass
    return "default"


def _com_release(ptr: ctypes.c_void_p) -> None:
    if ptr and ptr.value:
        try:
            vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(vtbl[2])(ptr)
        except Exception:  # noqa: BLE001
            pass


def list_apps(*, include_untitled: bool = False) -> list[AppWindowInfo]:
    """Enumerate active top-level windows across all Windows virtual desktops."""
    if not IS_WINDOWS:
        return []
    import win32gui  # noqa: PLC0415

    fg_hwnd = int(win32gui.GetForegroundWindow() or 0)
    p_vdm = _create_vdm()
    results: list[AppWindowInfo] = []
    try:
        def _enum(hwnd: int, _extra: Any) -> bool:
            h = int(hwnd)
            if not win32gui.IsWindowVisible(h):
                return True
            title = str(win32gui.GetWindowText(h) or "").strip()
            if not title and not include_untitled:
                return True
            try:
                rect = tuple(int(v) for v in win32gui.GetWindowRect(h))
            except Exception:  # noqa: BLE001
                rect = (0, 0, 0, 0)
            if rect[2] - rect[0] <= 0 or rect[3] - rect[1] <= 0:
                return True
            pid = get_window_pid(h)
            pname = get_process_name(pid)
            elev = is_process_elevated(pid)
            did = _vdm_get_desktop_id(p_vdm, h)
            results.append(
                AppWindowInfo(
                    hwnd=h,
                    pid=pid,
                    process_name=pname,
                    title=title,
                    is_elevated=elev,
                    desktop_id=did,
                    bounds=rect,  # type: ignore[arg-type]
                    is_foreground=(h == fg_hwnd),
                )
            )
            return True

        win32gui.EnumWindows(_enum, None)
    finally:
        _com_release(p_vdm)
    return results


def find_app_window(
    app: str = "",
    *,
    hwnd: Optional[int] = None,
    apps: Optional[list[AppWindowInfo]] = None,
) -> Optional[AppWindowInfo]:
    """Locate a matching window across all virtual desktops without stealing focus."""
    candidates = apps if apps is not None else list_apps()
    if hwnd is not None and int(hwnd):
        target = int(hwnd)
        for info in candidates:
            if info.hwnd == target:
                return info
        return None
    needle = str(app or "").strip().lower()
    if not needle:
        return None
    # Exact process match first, then process substring, then title substring
    for info in candidates:
        if info.process_name == needle or info.process_name == f"{needle}.exe":
            return info
    for info in candidates:
        if needle in info.process_name:
            return info
    for info in candidates:
        if needle in info.title.lower():
            return info
    return None

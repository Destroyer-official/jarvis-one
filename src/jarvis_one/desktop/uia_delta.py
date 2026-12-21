"""Foreground-only Windows UIA snapshots, silent pattern actuation & compact state diffs.

Design goals:
  * Foreground-only walk capped at <= 80 interactive controls with a 3 s hard timeout.
  * `Code.exe` safe-list: never walk VS Code unless `allow_vscode=True` / explicitly targeted.
  * Prefers silent UIA InvokePattern / ValuePattern / TogglePattern (no cursor hijack).
  * Zero external dependencies via native `ctypes` IUIAutomation COM client (with optional
    Win32 child-window fallback).
  * Compact `+added / -removed / ~changed` diffs keep incremental KV prefill under 100 tokens.
  * Enforces Privacy Blinder redaction & Ring-3 `<untrusted_screen_data>` framing.
"""

from __future__ import annotations

import ctypes
import os
import threading
import time
import uuid
from collections import deque
from ctypes import wintypes
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

from .privacy_guard import PrivacyBlinder, get_foreground_window_info, wrap_untrusted_screen_data
from .win32_actuation import ensure_dpi_awareness, get_virtual_screen_bounds, px_to_norm

IS_WINDOWS = os.name == "nt"

MAX_CONTROLS_DEFAULT = 80
HARD_TIMEOUT_S = 3.0

# UIA ControlType IDs considered interactive / semantically useful
UIA_BUTTON = 50000
UIA_CALENDAR = 50001
UIA_CHECKBOX = 50002
UIA_COMBOBOX = 50003
UIA_EDIT = 50004
UIA_HYPERLINK = 50005
UIA_LISTITEM = 50007
UIA_MENUITEM = 50011
UIA_RADIOBUTTON = 50013
UIA_SLIDER = 50015
UIA_TABITEM = 50019
UIA_TEXT = 50020
UIA_DOCUMENT = 50030
UIA_SPLITBUTTON = 50031
UIA_TREEITEM = 50024
UIA_CUSTOM = 50025

INTERACTIVE_TYPES: dict[int, str] = {
    UIA_BUTTON: "Button",
    UIA_CALENDAR: "Calendar",
    UIA_CHECKBOX: "CheckBox",
    UIA_COMBOBOX: "ComboBox",
    UIA_EDIT: "Edit",
    UIA_HYPERLINK: "Hyperlink",
    UIA_LISTITEM: "ListItem",
    UIA_MENUITEM: "MenuItem",
    UIA_RADIOBUTTON: "RadioButton",
    UIA_SLIDER: "Slider",
    UIA_TABITEM: "TabItem",
    UIA_TEXT: "Text",
    UIA_DOCUMENT: "Document",
    UIA_SPLITBUTTON: "SplitButton",
    UIA_TREEITEM: "TreeItem",
}

UIA_INVOKE_PATTERN_ID = 10000
UIA_VALUE_PATTERN_ID = 10002
UIA_SCROLL_PATTERN_ID = 10004
UIA_SELECTION_ITEM_PATTERN_ID = 10010
UIA_TOGGLE_PATTERN_ID = 10015
UIA_TREESCOPE_DESCENDANTS = 4

_CLSID_CUIAUTOMATION = "{FF48DBA4-60EF-4201-AA87-54103EEF594E}"
_IID_IUIAUTOMATION = "{30CBE57D-D9D0-452A-AB13-7AC5AC4825EE}"
_IID_INVOKE_PATTERN = "{FB377FBE-8EA6-46D5-9C73-6499642D3059}"
_IID_VALUE_PATTERN = "{A94CD8B1-0844-4CD6-9D2D-640537AB39E9}"
_IID_SCROLL_PATTERN = "{88F4D42A-E881-459D-A77C-73BBBB7E02DC}"
_IID_SELECTION_ITEM_PATTERN = "{A8EFA66A-0FDA-421A-9194-38021F3578EA}"
_IID_TOGGLE_PATTERN = "{94CF8058-9B8D-4AB9-8BFD-4CD0A33C8C70}"

_CLSCTX_INPROC_SERVER = 1
_COINIT_APARTMENTTHREADED = 0x2


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_str(cls, text: str) -> "_GUID":
        g = cls()
        ctypes.memmove(ctypes.byref(g), uuid.UUID(text).bytes_le, 16)
        return g


@dataclass(frozen=True)
class UIAControl:
    key: str
    control_type: str
    name: str
    automation_id: str = ""
    value: str = ""
    rect_px: tuple[int, int, int, int] = (0, 0, 0, 0)
    center_norm: tuple[float, float] = (0.0, 0.0)
    enabled: bool = True
    toggle_state: Optional[int] = None
    hwnd: int = 0

    def compact_line(self) -> str:
        parts = [f"{self.control_type}"]
        if self.name:
            parts.append(f"'{self.name[:48]}'")
        elif self.automation_id:
            parts.append(f"#{self.automation_id[:36]}")
        if self.value:
            parts.append(f"val='{self.value[:32]}'")
        if self.toggle_state is not None:
            parts.append(f"tog={self.toggle_state}")
        parts.append(f"@({self.center_norm[0]:.3f},{self.center_norm[1]:.3f})")
        return " ".join(parts)

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "control_type": self.control_type,
            "name": self.name,
            "automation_id": self.automation_id,
            "value": self.value,
            "rect_px": list(self.rect_px),
            "center_norm": [round(self.center_norm[0], 4), round(self.center_norm[1], 4)],
            "enabled": self.enabled,
            "toggle_state": self.toggle_state,
            "hwnd": self.hwnd,
        }


@dataclass
class UIASnapshot:
    hwnd: int
    title: str
    process_name: str
    controls: list[UIAControl] = field(default_factory=list)
    blocked: bool = False
    skipped_reason: str = ""
    latency_ms: float = 0.0
    backend: str = "uia_com"
    timestamp: float = field(default_factory=time.monotonic)

    def to_prompt_text(self, *, wrap_ring3: bool = True, max_items: int = 40) -> str:
        if self.blocked:
            return f"[PRIVACY_BLINDER: {self.skipped_reason}]"
        if self.skipped_reason:
            return f"[UIA_SKIPPED: {self.skipped_reason}]"
        lines = [f"Window: {self.title[:80]} ({self.process_name}) [{len(self.controls)} controls]"]
        for c in self.controls[:max_items]:
            lines.append(f"  {c.compact_line()}")
        body = "\n".join(lines)
        return wrap_untrusted_screen_data(body, source=f"uia:{self.process_name or 'window'}") if wrap_ring3 else body


@dataclass
class UIADelta:
    added: list[UIAControl]
    removed: list[UIAControl]
    changed: list[tuple[UIAControl, UIAControl]]  # (prev, curr)
    window_changed: bool
    title: str
    process_name: str
    blocked: bool = False
    skipped_reason: str = ""

    def format_compact(self, *, max_chars: int = 360, wrap_ring3: bool = True) -> str:
        """Compact `+added / -removed / ~changed` diff keeping KV prefill under ~100 tokens."""
        if self.blocked:
            return f"[PRIVACY_BLINDER: {self.skipped_reason}]"
        if self.skipped_reason:
            return f"[UIA_SKIPPED: {self.skipped_reason}]"
        lines: list[str] = []
        if self.window_changed:
            lines.append(f"@win {self.title[:60]} ({self.process_name})")
        for c in self.added:
            lines.append(f"+ {c.compact_line()}")
        for c in self.removed:
            lines.append(f"- {c.compact_line()}")
        for _old, new in self.changed:
            lines.append(f"~ {new.compact_line()}")
        if not lines:
            lines.append("= no UI change")
        raw = "\n".join(lines)
        if len(raw) > max_chars:
            raw = raw[: max_chars - 3].rstrip() + "..."
        return wrap_untrusted_screen_data(raw, source=f"uia_delta:{self.process_name or 'window'}") if wrap_ring3 else raw

    @property
    def est_tokens(self) -> int:
        return max(1, len(self.format_compact(wrap_ring3=False)) // 4)


def compute_uia_delta(prev: Optional[UIASnapshot], curr: UIASnapshot) -> UIADelta:
    """Compute a minimal `+added / -removed / ~changed` diff between two snapshots."""
    if curr.blocked or curr.skipped_reason:
        return UIADelta(
            added=[],
            removed=[],
            changed=[],
            window_changed=(prev is None or prev.hwnd != curr.hwnd),
            title="" if curr.blocked else curr.title,
            process_name=curr.process_name,
            blocked=curr.blocked,
            skipped_reason=curr.skipped_reason,
        )
    if prev is None or prev.blocked or prev.hwnd != curr.hwnd:
        return UIADelta(
            added=list(curr.controls),
            removed=[],
            changed=[],
            window_changed=True,
            title=curr.title,
            process_name=curr.process_name,
        )
    prev_map = {c.key: c for c in prev.controls}
    curr_map = {c.key: c for c in curr.controls}
    added = [c for k, c in curr_map.items() if k not in prev_map]
    removed = [c for k, c in prev_map.items() if k not in curr_map]
    changed: list[tuple[UIAControl, UIAControl]] = []
    for k, nc in curr_map.items():
        oc = prev_map.get(k)
        if oc is not None and (oc.value != nc.value or oc.name != nc.name or oc.toggle_state != nc.toggle_state or oc.enabled != nc.enabled):
            changed.append((oc, nc))
    return UIADelta(
        added=added,
        removed=removed,
        changed=changed,
        window_changed=(prev.title != curr.title),
        title=curr.title,
        process_name=curr.process_name,
    )


# ── Native ctypes IUIAutomation COM helpers ──────────────────────────────────
def _com_vtbl(ptr: ctypes.c_void_p) -> Any:
    return ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents


def _com_release(ptr: ctypes.c_void_p) -> None:
    if ptr and ptr.value:
        vtbl = _com_vtbl(ptr)
        ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(vtbl[2])(ptr)


def _bstr_to_str(bstr: ctypes.c_void_p) -> str:
    if not bstr or not bstr.value:
        return ""
    try:
        return ctypes.wstring_at(bstr.value)
    finally:
        ctypes.windll.oleaut32.SysFreeString(bstr)


def _uia_get_str(elem: ctypes.c_void_p, vtbl_idx: int) -> str:
    vtbl = _com_vtbl(elem)
    fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(vtbl[vtbl_idx])
    out = ctypes.c_void_p()
    if fn(elem, ctypes.byref(out)) == 0 and out.value:
        return _bstr_to_str(out)
    return ""


def _uia_get_int(elem: ctypes.c_void_p, vtbl_idx: int, default: int = 0) -> int:
    vtbl = _com_vtbl(elem)
    fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int))(vtbl[vtbl_idx])
    out = ctypes.c_int(default)
    if fn(elem, ctypes.byref(out)) == 0:
        return int(out.value)
    return default


def _uia_get_rect(elem: ctypes.c_void_p) -> tuple[int, int, int, int]:
    vtbl = _com_vtbl(elem)
    fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(wintypes.RECT))(vtbl[43])
    rc = wintypes.RECT()
    if fn(elem, ctypes.byref(rc)) == 0:
        return (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
    return (0, 0, 0, 0)


def _uia_get_pattern(elem: ctypes.c_void_p, pattern_id: int, iid_str: str) -> ctypes.c_void_p:
    vtbl = _com_vtbl(elem)
    iid = _GUID.from_str(iid_str)
    # GetCurrentPatternAs (vtable 14): (this, patternId, riid, void** ppPattern)
    fn = ctypes.WINFUNCTYPE(
        ctypes.c_long,
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    )(vtbl[14])
    pat = ctypes.c_void_p()
    if fn(elem, pattern_id, ctypes.byref(iid), ctypes.byref(pat)) == 0 and pat.value:
        return pat
    return ctypes.c_void_p()


def _create_uia_instance() -> ctypes.c_void_p:
    ole32 = ctypes.windll.ole32
    ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED)
    clsid = _GUID.from_str(_CLSID_CUIAUTOMATION)
    iid = _GUID.from_str(_IID_IUIAUTOMATION)
    p_uia = ctypes.c_void_p()
    hr = ole32.CoCreateInstance(ctypes.byref(clsid), None, _CLSCTX_INPROC_SERVER, ctypes.byref(iid), ctypes.byref(p_uia))
    if hr != 0 or not p_uia.value:
        raise OSError(f"CoCreateInstance(CUIAutomation) failed: 0x{hr & 0xFFFFFFFF:08X}")
    return p_uia


def _element_from_hwnd(p_uia: ctypes.c_void_p, hwnd: int) -> ctypes.c_void_p:
    vtbl = _com_vtbl(p_uia)
    fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wintypes.HWND, ctypes.POINTER(ctypes.c_void_p))(vtbl[6])
    elem = ctypes.c_void_p()
    if fn(p_uia, wintypes.HWND(hwnd), ctypes.byref(elem)) == 0 and elem.value:
        return elem
    return ctypes.c_void_p()


def _create_true_condition(p_uia: ctypes.c_void_p) -> ctypes.c_void_p:
    vtbl = _com_vtbl(p_uia)
    fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(vtbl[21])
    cond = ctypes.c_void_p()
    if fn(p_uia, ctypes.byref(cond)) == 0 and cond.value:
        return cond
    return ctypes.c_void_p()


def _get_control_view_walker(p_uia: ctypes.c_void_p) -> ctypes.c_void_p:
    vtbl = _com_vtbl(p_uia)
    fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(vtbl[14])
    walker = ctypes.c_void_p()
    if fn(p_uia, ctypes.byref(walker)) == 0 and walker.value:
        return walker
    return ctypes.c_void_p()


def _walker_first_child(walker: ctypes.c_void_p, elem: ctypes.c_void_p) -> ctypes.c_void_p:
    vtbl = _com_vtbl(walker)
    fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(vtbl[4])
    child = ctypes.c_void_p()
    if fn(walker, elem, ctypes.byref(child)) == 0 and child.value:
        return child
    return ctypes.c_void_p()


def _walker_next_sibling(walker: ctypes.c_void_p, elem: ctypes.c_void_p) -> ctypes.c_void_p:
    vtbl = _com_vtbl(walker)
    fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(vtbl[6])
    sib = ctypes.c_void_p()
    if fn(walker, elem, ctypes.byref(sib)) == 0 and sib.value:
        return sib
    return ctypes.c_void_p()


def _find_all_descendants(elem: ctypes.c_void_p, cond: ctypes.c_void_p) -> list[ctypes.c_void_p]:
    vtbl = _com_vtbl(elem)
    fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(vtbl[6])
    arr = ctypes.c_void_p()
    if fn(elem, UIA_TREESCOPE_DESCENDANTS, cond, ctypes.byref(arr)) != 0 or not arr.value:
        return []
    out: list[ctypes.c_void_p] = []
    try:
        av = _com_vtbl(arr)
        get_len = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int))(av[3])
        get_el = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(av[4])
        length = ctypes.c_int(0)
        if get_len(arr, ctypes.byref(length)) != 0:
            return []
        for i in range(int(length.value)):
            child = ctypes.c_void_p()
            if get_el(arr, i, ctypes.byref(child)) == 0 and child.value:
                out.append(child)
    finally:
        _com_release(arr)
    return out


class UIADeltaTracker:
    """Foreground-only UIA snapshotter with Code.exe guard, Privacy Blinder & silent patterns."""

    def __init__(
        self,
        *,
        max_controls: int = MAX_CONTROLS_DEFAULT,
        timeout_s: float = HARD_TIMEOUT_S,
        privacy_blinder: Optional[PrivacyBlinder] = None,
    ) -> None:
        self.max_controls = max(1, min(80, int(max_controls)))
        self.timeout_s = max(0.2, min(10.0, float(timeout_s)))
        self.privacy_blinder = privacy_blinder or PrivacyBlinder()
        self._last_snapshot: Optional[UIASnapshot] = None
        if IS_WINDOWS:
            ensure_dpi_awareness()

    def reset(self) -> None:
        self._last_snapshot = None

    def _resolve_target_window(
        self,
        *,
        hwnd: Optional[int] = None,
        app: str = "",
        title_override: Optional[str] = None,
        process_override: Optional[str] = None,
    ) -> tuple[int, str, str]:
        if app or (hwnd is not None and int(hwnd)):
            from .background_driver import find_app_window, get_process_name, get_window_pid  # noqa: PLC0415

            info = find_app_window(app, hwnd=hwnd) if app else None
            if info is not None:
                return info.hwnd, (info.title if title_override is None else str(title_override)), (
                    info.process_name if process_override is None else str(process_override).lower()
                )
            if hwnd is not None and int(hwnd):
                h = int(hwnd)
                title = str(title_override) if title_override is not None else ""
                if title_override is None:
                    try:
                        import win32gui  # noqa: PLC0415

                        title = str(win32gui.GetWindowText(h) or "")
                    except Exception:  # noqa: BLE001
                        pass
                proc = str(process_override).lower() if process_override is not None else get_process_name(get_window_pid(h))
                return h, title, proc
            return 0, "", ""
        fg_hwnd, fg_title, fg_proc = get_foreground_window_info()
        return (
            fg_hwnd,
            fg_title if title_override is None else str(title_override),
            fg_proc if process_override is None else str(process_override).lower(),
        )

    def snapshot_foreground(
        self,
        *,
        hwnd: Optional[int] = None,
        app: str = "",
        raise_window: bool = False,
        allow_vscode: bool = False,
        title_override: Optional[str] = None,
        process_override: Optional[str] = None,
    ) -> UIASnapshot:
        """Capture a bounded (<=80 controls, 3 s timeout) snapshot of foreground OR background app window."""
        t0 = time.perf_counter()
        if not IS_WINDOWS:
            return UIASnapshot(hwnd=0, title="", process_name="", skipped_reason="non_windows", backend="none")

        target_hwnd, title, proc = self._resolve_target_window(
            hwnd=hwnd, app=app, title_override=title_override, process_override=process_override
        )
        if raise_window and target_hwnd:
            try:
                import win32gui  # noqa: PLC0415

                win32gui.SetForegroundWindow(target_hwnd)
            except Exception:  # noqa: BLE001
                pass

        decision = self.privacy_blinder.check_window(title, proc)
        if decision.blocked:
            snap = UIASnapshot(
                hwnd=target_hwnd,
                title="",
                process_name=decision.process_name,
                blocked=True,
                skipped_reason=decision.reason,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                backend="privacy_blinder",
            )
            self._last_snapshot = snap
            return snap

        if self.privacy_blinder.is_walk_protected(proc, explicitly_targeted=allow_vscode):
            snap = UIASnapshot(
                hwnd=target_hwnd,
                title=title,
                process_name=proc,
                skipped_reason=f"protected_process:{proc} (pass allow_vscode=True to target explicitly)",
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                backend="safe_list",
            )
            self._last_snapshot = snap
            return snap

        if not target_hwnd:
            return UIASnapshot(hwnd=0, title="", process_name="", skipped_reason="no_foreground_window", backend="none")

        result_box: list[UIASnapshot] = []
        err_box: list[Exception] = []

        def _worker() -> None:
            try:
                result_box.append(self._walk_hwnd_uia(target_hwnd, title, proc, t0))
            except Exception as exc:  # noqa: BLE001
                err_box.append(exc)

        th = threading.Thread(target=_worker, name="jarvis-uia-walk", daemon=True)
        th.start()
        th.join(timeout=self.timeout_s)
        if th.is_alive():
            snap = UIASnapshot(
                hwnd=target_hwnd,
                title=title,
                process_name=proc,
                skipped_reason=f"uia_timeout_{self.timeout_s:.1f}s",
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                backend="timeout",
            )
            self._last_snapshot = snap
            return snap
        if result_box:
            snap = result_box[0]
            self._last_snapshot = snap
            return snap
        return UIASnapshot(
            hwnd=target_hwnd,
            title=title,
            process_name=proc,
            skipped_reason=f"uia_error:{err_box[0]}" if err_box else "uia_empty",
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            backend="error",
        )

    def delta_foreground(
        self,
        *,
        hwnd: Optional[int] = None,
        allow_vscode: bool = False,
    ) -> tuple[UIASnapshot, UIADelta]:
        prev = self._last_snapshot
        curr = self.snapshot_foreground(hwnd=hwnd, allow_vscode=allow_vscode)
        return curr, compute_uia_delta(prev, curr)

    def _walk_hwnd_uia(self, hwnd: int, title: str, proc: str, t0: float) -> UIASnapshot:
        bounds = get_virtual_screen_bounds()
        controls: list[UIAControl] = []
        p_uia = _create_uia_instance()
        try:
            root = _element_from_hwnd(p_uia, hwnd)
            if not root or not root.value:
                return UIASnapshot(
                    hwnd=hwnd,
                    title=title,
                    process_name=proc,
                    skipped_reason="element_from_handle_failed",
                    latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                    backend="uia_com",
                )
            try:
                walker = _get_control_view_walker(p_uia)
                try:
                    deadline = time.monotonic() + self.timeout_s
                    # Bounded BFS via ControlViewWalker stops immediately at max_controls (<=80)
                    # instead of scanning entire Chromium/UWP trees via FindAll.
                    queue: deque[tuple[ctypes.c_void_p, int]] = deque()
                    max_nodes = max(self.max_controls * 6, 480)
                    first = _walker_first_child(walker, root) if walker.value else ctypes.c_void_p()
                    while first.value and len(queue) < max_nodes:
                        queue.append((first, 1))
                        nxt = _walker_next_sibling(walker, first)
                        first = nxt
                    idx = 0
                    visited = 0
                    while queue:
                        el, depth = queue.popleft()
                        visited += 1
                        idx += 1
                        try:
                            if len(controls) >= self.max_controls or visited > max_nodes or time.monotonic() > deadline:
                                continue
                            ctype_id = _uia_get_int(el, 21, 0)
                            if ctype_id not in INTERACTIVE_TYPES:
                                # Containers must still expose descendants, but skip expensive
                                # name/value/pattern property reads for non-interactive nodes.
                                if depth < 18 and walker.value and (visited + len(queue)) < max_nodes:
                                    ch = _walker_first_child(walker, el)
                                    while ch.value and len(queue) < max_nodes:
                                        queue.append((ch, depth + 1))
                                        ch = _walker_next_sibling(walker, ch)
                                continue
                            if _uia_get_int(el, 38, 0):  # IsOffscreen
                                continue
                            rect = _uia_get_rect(el)
                            if rect[2] <= rect[0] or rect[3] <= rect[1]:
                                continue
                            # Enqueue descendants only after the element has passed cheap
                            # type/offscreen/geometry filters.
                            if depth < 18 and walker.value and (visited + len(queue)) < max_nodes:
                                ch = _walker_first_child(walker, el)
                                while ch.value and len(queue) < max_nodes:
                                    queue.append((ch, depth + 1))
                                    ch = _walker_next_sibling(walker, ch)
                            name = _uia_get_str(el, 23).strip()
                            aid = _uia_get_str(el, 29).strip()
                            if not name and not aid:
                                continue
                            enabled = bool(_uia_get_int(el, 28, 1))
                            value = ""
                            tog_state: Optional[int] = None
                            if ctype_id in (UIA_EDIT, UIA_COMBOBOX, UIA_DOCUMENT):
                                vpat = _uia_get_pattern(el, UIA_VALUE_PATTERN_ID, _IID_VALUE_PATTERN)
                                if vpat.value:
                                    try:
                                        value = _uia_get_str(vpat, 4)[:80]
                                    finally:
                                        _com_release(vpat)
                            elif ctype_id == UIA_CHECKBOX:
                                tpat = _uia_get_pattern(el, UIA_TOGGLE_PATTERN_ID, _IID_TOGGLE_PATTERN)
                                if tpat.value:
                                    try:
                                        tog_state = _uia_get_int(tpat, 4, 0)
                                    finally:
                                        _com_release(tpat)
                            cx = (rect[0] + rect[2]) * 0.5
                            cy = (rect[1] + rect[3]) * 0.5
                            cn = px_to_norm(cx, cy, bounds)
                            ctype_name = INTERACTIVE_TYPES[ctype_id]
                            key = f"{ctype_name}:{aid or name}:{idx if not aid and not name else ''}"
                            controls.append(
                                UIAControl(
                                    key=key,
                                    control_type=ctype_name,
                                    name=name[:80],
                                    automation_id=aid[:64],
                                    value=value,
                                    rect_px=rect,
                                    center_norm=cn,
                                    enabled=enabled,
                                    toggle_state=tog_state,
                                    hwnd=hwnd,
                                )
                            )
                        finally:
                            _com_release(el)
                finally:
                    _com_release(walker)
            finally:
                _com_release(root)
        finally:
            _com_release(p_uia)

        return UIASnapshot(
            hwnd=hwnd,
            title=title,
            process_name=proc,
            controls=controls,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            backend="uia_com",
        )

    # ── Silent UIA pattern actuation (zero cursor movement!) ──────────────────
    def _find_matching_element(
        self,
        hwnd: int,
        *,
        name: str = "",
        automation_id: str = "",
        control_type: str = "",
    ) -> tuple[ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]:
        """Return (p_uia, root, matched_elem) or empty pointers if not found."""
        p_uia = _create_uia_instance()
        root = _element_from_hwnd(p_uia, hwnd)
        if not root.value:
            _com_release(p_uia)
            return (ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p())
        cond = _create_true_condition(p_uia)
        elems = _find_all_descendants(root, cond) if cond.value else []
        _com_release(cond)

        target_name = str(name or "").strip().lower()
        target_aid = str(automation_id or "").strip().lower()
        target_ct = str(control_type or "").strip().lower()

        matched = ctypes.c_void_p()
        for el in elems:
            if matched.value:
                _com_release(el)
                continue
            ct_name = INTERACTIVE_TYPES.get(_uia_get_int(el, 21, 0), "").lower()
            el_name = _uia_get_str(el, 23).strip().lower()
            el_aid = _uia_get_str(el, 29).strip().lower()
            ok = True
            if target_ct and ct_name != target_ct:
                ok = False
            if target_aid and el_aid != target_aid:
                ok = False
            if target_name and target_name != el_name and target_name not in el_name:
                ok = False
            if ok and (target_name or target_aid):
                matched = el
            else:
                _com_release(el)
        if not matched.value:
            _com_release(root)
            _com_release(p_uia)
            return (ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p())
        return (p_uia, root, matched)

    def invoke(
        self,
        *,
        name: str = "",
        automation_id: str = "",
        control_type: str = "",
        hwnd: Optional[int] = None,
        app: str = "",
        raise_window: bool = False,
        allow_vscode: bool = False,
    ) -> dict[str, Any]:
        """Silently invoke a UIA control via InvokePattern/TogglePattern/SelectionItemPattern (no cursor move)."""
        t0 = time.perf_counter()
        if not IS_WINDOWS:
            return {"ok": False, "error": "non_windows"}
        target_hwnd, fg_title, fg_proc = self._resolve_target_window(hwnd=hwnd, app=app)
        if not target_hwnd:
            return {"ok": False, "error": f"no_target_window(app={app!r}, hwnd={hwnd!r})"}
        if raise_window:
            try:
                import win32gui  # noqa: PLC0415

                win32gui.SetForegroundWindow(target_hwnd)
            except Exception:  # noqa: BLE001
                pass
        dec = self.privacy_blinder.check_window(fg_title, fg_proc)
        if dec.blocked:
            return {"ok": False, "blocked": True, "error": dec.reason}
        if self.privacy_blinder.is_walk_protected(fg_proc, explicitly_targeted=allow_vscode):
            return {"ok": False, "error": f"protected_process:{fg_proc}"}

        p_uia, root, elem = self._find_matching_element(
            target_hwnd, name=name, automation_id=automation_id, control_type=control_type
        )
        if not elem.value:
            return {"ok": False, "error": f"no_uia_match(name={name!r}, id={automation_id!r})"}
        try:
            inv = _uia_get_pattern(elem, UIA_INVOKE_PATTERN_ID, _IID_INVOKE_PATTERN)
            if inv.value:
                try:
                    vtbl = _com_vtbl(inv)
                    hr = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(vtbl[3])(inv)
                    if hr == 0:
                        return {
                            "ok": True,
                            "pattern": "InvokePattern",
                            "cursor_moved": False,
                            "raised": bool(raise_window),
                            "hwnd": target_hwnd,
                            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                        }
                finally:
                    _com_release(inv)
            tog = _uia_get_pattern(elem, UIA_TOGGLE_PATTERN_ID, _IID_TOGGLE_PATTERN)
            if tog.value:
                try:
                    vtbl = _com_vtbl(tog)
                    hr = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(vtbl[3])(tog)
                    if hr == 0:
                        return {
                            "ok": True,
                            "pattern": "TogglePattern",
                            "cursor_moved": False,
                            "raised": bool(raise_window),
                            "hwnd": target_hwnd,
                            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                        }
                finally:
                    _com_release(tog)
            sel = _uia_get_pattern(elem, UIA_SELECTION_ITEM_PATTERN_ID, _IID_SELECTION_ITEM_PATTERN)
            if sel.value:
                try:
                    vtbl = _com_vtbl(sel)
                    hr = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(vtbl[3])(sel)
                    if hr == 0:
                        return {
                            "ok": True,
                            "pattern": "SelectionItemPattern",
                            "cursor_moved": False,
                            "raised": bool(raise_window),
                            "hwnd": target_hwnd,
                            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                        }
                finally:
                    _com_release(sel)
            return {"ok": False, "error": "control_lacks_invoke_toggle_or_selection_pattern"}
        finally:
            _com_release(elem)
            _com_release(root)
            _com_release(p_uia)

    def _win32_bg_set_text(self, hwnd: int, text: str) -> bool:
        """Silent Win32 WM_SETTEXT fallback for background Edit/RichEdit controls (0 focus steal)."""
        try:
            import win32con  # noqa: PLC0415
            import win32gui  # noqa: PLC0415

            targets: list[int] = []

            def _enum_ch(ch: int, _extra: Any) -> bool:
                cls = str(win32gui.GetClassName(ch) or "").lower()
                if cls in ("edit", "richeditd2dpt", "richedit20w", "richedit50w"):
                    targets.append(int(ch))
                return True

            win32gui.EnumChildWindows(int(hwnd), _enum_ch, None)
            if not targets:
                return False
            win32gui.SendMessage(targets[0], win32con.WM_SETTEXT, 0, str(text or ""))
            return True
        except Exception:  # noqa: BLE001
            return False

    def set_value(
        self,
        text: str,
        *,
        name: str = "",
        automation_id: str = "",
        control_type: str = "",
        hwnd: Optional[int] = None,
        app: str = "",
        raise_window: bool = False,
        allow_vscode: bool = False,
    ) -> dict[str, Any]:
        """Silently set text on a background/foreground UIA control via ValuePattern or WM_SETTEXT."""
        t0 = time.perf_counter()
        if not IS_WINDOWS:
            return {"ok": False, "error": "non_windows"}
        target_hwnd, fg_title, fg_proc = self._resolve_target_window(hwnd=hwnd, app=app)
        if not target_hwnd:
            return {"ok": False, "error": f"no_target_window(app={app!r}, hwnd={hwnd!r})"}
        if raise_window:
            try:
                import win32gui  # noqa: PLC0415

                win32gui.SetForegroundWindow(target_hwnd)
            except Exception:  # noqa: BLE001
                pass
        dec = self.privacy_blinder.check_window(fg_title, fg_proc)
        if dec.blocked:
            return {"ok": False, "blocked": True, "error": dec.reason}
        if self.privacy_blinder.is_walk_protected(fg_proc, explicitly_targeted=allow_vscode):
            return {"ok": False, "error": f"protected_process:{fg_proc}"}

        # Try UIA ValuePattern first when name/id/control_type specified
        if name or automation_id or control_type:
            p_uia, root, elem = self._find_matching_element(
                target_hwnd, name=name, automation_id=automation_id, control_type=control_type
            )
            if elem.value:
                try:
                    vpat = _uia_get_pattern(elem, UIA_VALUE_PATTERN_ID, _IID_VALUE_PATTERN)
                    if vpat.value:
                        try:
                            bstr = ctypes.windll.oleaut32.SysAllocString(str(text or ""))
                            try:
                                vtbl = _com_vtbl(vpat)
                                hr = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)(vtbl[3])(vpat, bstr)
                            finally:
                                if bstr:
                                    ctypes.windll.oleaut32.SysFreeString(bstr)
                            if hr == 0:
                                return {
                                    "ok": True,
                                    "pattern": "ValuePattern",
                                    "cursor_moved": False,
                                    "raised": bool(raise_window),
                                    "hwnd": target_hwnd,
                                    "chars": len(str(text or "")),
                                    "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                                }
                        finally:
                            _com_release(vpat)
                finally:
                    _com_release(elem)
                    _com_release(root)
                    _com_release(p_uia)

        # Silent Win32 WM_SETTEXT fallback for background Notepad/Edit/RichEdit controls
        if self._win32_bg_set_text(target_hwnd, str(text or "")):
            return {
                "ok": True,
                "pattern": "WM_SETTEXT",
                "cursor_moved": False,
                "raised": bool(raise_window),
                "hwnd": target_hwnd,
                "chars": len(str(text or "")),
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        return {"ok": False, "error": f"no_uia_value_or_edit_match(name={name!r}, id={automation_id!r})"}

    def scroll_element(
        self,
        *,
        vertical: int = 2,
        horizontal: int = 0,
        name: str = "",
        automation_id: str = "",
        hwnd: Optional[int] = None,
        app: str = "",
    ) -> dict[str, Any]:
        """Silently scroll a background/foreground UIA control via ScrollPattern (no cursor move)."""
        t0 = time.perf_counter()
        if not IS_WINDOWS:
            return {"ok": False, "error": "non_windows"}
        target_hwnd, fg_title, fg_proc = self._resolve_target_window(hwnd=hwnd, app=app)
        if not target_hwnd:
            return {"ok": False, "error": "no_target_window"}
        dec = self.privacy_blinder.check_window(fg_title, fg_proc)
        if dec.blocked:
            return {"ok": False, "blocked": True, "error": dec.reason}
        p_uia, root, elem = self._find_matching_element(target_hwnd, name=name, automation_id=automation_id)
        if not elem.value:
            return {"ok": False, "error": "no_uia_match"}
        try:
            spat = _uia_get_pattern(elem, UIA_SCROLL_PATTERN_ID, _IID_SCROLL_PATTERN)
            if not spat.value:
                return {"ok": False, "error": "control_lacks_scroll_pattern"}
            try:
                # ScrollAmount: LargeDecrement=0, SmallDecrement=1, NoAmount=2, LargeIncrement=3, SmallIncrement=4
                h_amt = 2 if horizontal == 0 else (4 if horizontal > 0 else 1)
                v_amt = 2 if vertical == 0 else (4 if vertical > 0 else 1)
                vtbl = _com_vtbl(spat)
                hr = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.c_int)(vtbl[3])(spat, h_amt, v_amt)
                return {
                    "ok": hr == 0,
                    "pattern": "ScrollPattern",
                    "cursor_moved": False,
                    "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                }
            finally:
                _com_release(spat)
        finally:
            _com_release(elem)
            _com_release(root)
            _com_release(p_uia)

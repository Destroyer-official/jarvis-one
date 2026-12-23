"""Foreground-only Windows UIA snapshots, silent pattern actuation & compact state diffs.

Design goals:
  * Foreground-only walk capped at <= 80 interactive controls with a 3 s hard timeout.
  * `Code.exe` safe-list: never walk VS Code unless `allow_vscode=True` / explicitly targeted.
  * Uses a bounded Win32 child snapshot for fully recognized native controls; otherwise uses
    the native `ctypes` IUIAutomation COM client and its silent patterns.
  * Compact `+added / -removed / ~changed` diffs keep incremental KV prefill under 100 tokens.
  * Enforces Privacy Blinder redaction & Ring-3 `<untrusted_screen_data>` framing.
"""

from __future__ import annotations

import ctypes
import json
import os
import threading
import time
import uuid
from collections import deque
from ctypes import wintypes
from dataclasses import dataclass, field, replace
from functools import wraps
from typing import Any, Optional

from .privacy_guard import PrivacyBlinder, get_foreground_window_info, wrap_untrusted_screen_data
from .win32_actuation import ensure_dpi_awareness, get_virtual_screen_bounds, px_to_norm

IS_WINDOWS = os.name == "nt"

MAX_CONTROLS_DEFAULT = 80
HARD_TIMEOUT_S = 3.0
SNAPSHOT_CACHE_TTL_S = 0.15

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

_NATIVE_EDIT_CLASSES = frozenset(
    {"edit", "document", "richedit", "richeditd2dpt", "richedit20w", "richedit50w"}
)
_NATIVE_CONTROL_CLASSES = frozenset({"button", "static"}) | _NATIVE_EDIT_CLASSES
_PLANNER_ACTIONABLE_TYPES = frozenset(
    {
        "button",
        "menuitem",
        "tabitem",
        "checkbox",
        "radiobutton",
        "combobox",
        "listitem",
        "hyperlink",
    }
)
PLANNER_MAX_ITEMS = 40

_UIA_VTBL_CREATE_CACHE_REQUEST = 20
_UIA_VTBL_CACHE_ADD_PROPERTY = 3
_UIA_VTBL_CACHE_PUT_TREE_SCOPE = 7
_UIA_VTBL_WALKER_GET_CONDITION = 15
_UIA_VTBL_ELEMENT_FIND_ALL_BUILD_CACHE = 8
_UIA_VTBL_ELEMENT_ARRAY_GET_LENGTH = 3
_UIA_VTBL_ELEMENT_ARRAY_GET_ELEMENT = 4
_UIA_VTBL_CACHED_CONTROL_TYPE = 53
_UIA_VTBL_CACHED_NAME = 55
_UIA_VTBL_CACHED_IS_ENABLED = 60
_UIA_VTBL_CACHED_AUTOMATION_ID = 61
_UIA_VTBL_CACHED_IS_OFFSCREEN = 70
_UIA_VTBL_CACHED_BOUNDING_RECTANGLE = 75
_UIA_PROPERTY_IDS = (30001, 30003, 30005, 30010, 30011, 30022)
_UIA_TREE_SCOPE_ELEMENT = 1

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
_COINIT_MULTITHREADED = 0x0
_UIA_COM_LOCK = threading.RLock()
_UIA_WALK_ACTIVE = threading.Lock()


def _serialized_uia_com(method):
    """Serialize native UIA COM calls across all tracker threads."""
    @wraps(method)
    def wrapped(*args, **kwargs):
        if not _UIA_COM_LOCK.acquire(timeout=1.0):
            return {"ok": False, "error": "uia_com_busy"}
        try:
            return method(*args, **kwargs)
        finally:
            _UIA_COM_LOCK.release()

    return wrapped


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
    value_pattern_available: bool = False
    native_class: str = ""

    @property
    def supports_value_input(self) -> bool:
        return self.value_pattern_available or self.native_class.casefold() in _NATIVE_EDIT_CLASSES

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
            "value_pattern_available": self.value_pattern_available,
            "native_class": self.native_class,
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
    cache_hit: bool = False

    def planner_control_sections(
        self, *, max_items: int = PLANNER_MAX_ITEMS
    ) -> tuple[
        list[tuple[int, UIAControl]],
        list[tuple[int, UIAControl]],
        list[UIAControl],
    ]:
        title = self.title.strip().casefold()
        editable_indices: list[int] = []
        actionable_indices: list[int] = []
        for index, control in enumerate(self.controls):
            is_title = bool(title and control.name.strip().casefold() == title)
            if not control.enabled or is_title:
                continue
            if control.supports_value_input:
                editable_indices.append(index)
            if control.control_type.casefold() in _PLANNER_ACTIONABLE_TYPES:
                actionable_indices.append(index)

        target_indices = list(dict.fromkeys(editable_indices + actionable_indices))[
            : max(0, int(max_items))
        ]
        target_ids = {index: target_id for target_id, index in enumerate(target_indices, 1)}
        editable = [
            (target_ids[index], self.controls[index])
            for index in editable_indices
            if index in target_ids
        ]
        actionable = [
            (target_ids[index], self.controls[index])
            for index in actionable_indices
            if index in target_ids
        ]
        target_index_set = set(target_indices)
        readonly = [
            control
            for index, control in enumerate(self.controls)
            if index not in target_index_set
        ][: max(0, int(max_items))]
        return editable, actionable, readonly

    def to_prompt_text(self, *, wrap_ring3: bool = True, max_items: int = 40) -> str:
        if self.blocked:
            return f"[PRIVACY_BLINDER: {self.skipped_reason}]"
        if self.skipped_reason:
            return f"[UIA_SKIPPED: {self.skipped_reason}]"
        editable, actionable, readonly = self.planner_control_sections(max_items=max_items)
        lines = [
            f"Window context only (not a target): title={json.dumps(self.title[:80])} "
            f"process={json.dumps(self.process_name)}",
            "EDITABLE_CONTROLS (ui_set_text may target only these integer ids):",
        ]
        for target_id, control in editable:
            parts = [
                f"id={target_id}",
                control.control_type,
                f"name={json.dumps(control.name[:80], ensure_ascii=True)}",
            ]
            if control.automation_id:
                parts.append(f"automation_id={json.dumps(control.automation_id[:64])}")
            if control.value:
                parts.append(f"value={json.dumps(control.value[:80], ensure_ascii=True)}")
            lines.append("  " + " ".join(parts))
        lines.append("ACTIONABLE_CONTROLS (ui_invoke may target only these integer ids):")
        for target_id, control in actionable:
            parts = [
                f"id={target_id}",
                control.control_type,
                f"name={json.dumps(control.name[:80], ensure_ascii=True)}",
            ]
            if control.automation_id:
                parts.append(f"automation_id={json.dumps(control.automation_id[:64])}")
            lines.append("  " + " ".join(parts))
        lines.append("READONLY_STATE (observe only; never target; no ids):")
        for control in readonly:
            name = control.name.strip()
            value = control.value.strip()
            if name and value and name.casefold() != value.casefold():
                state = f"{name} is {value}"
            else:
                state = name or value or control.control_type
            lines.append(f"  {json.dumps(state[:112], ensure_ascii=True)}")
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
        try:
            vtbl = _com_vtbl(ptr)
            ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(vtbl[2])(ptr)
        except Exception:
            pass


def _sys_alloc_string(value: str) -> ctypes.c_void_p:
    allocate = ctypes.windll.oleaut32.SysAllocString
    allocate.argtypes = [ctypes.c_wchar_p]
    allocate.restype = ctypes.c_void_p
    return ctypes.c_void_p(allocate(value))


def _sys_free_string(value: ctypes.c_void_p) -> None:
    if not value or not value.value:
        return
    free = ctypes.windll.oleaut32.SysFreeString
    free.argtypes = [ctypes.c_void_p]
    free.restype = None
    free(value)


def _bstr_to_str(bstr: ctypes.c_void_p) -> str:
    if not bstr or not bstr.value:
        return ""
    try:
        return ctypes.wstring_at(bstr.value)
    finally:
        _sys_free_string(bstr)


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
    return _uia_get_rect_at(elem, 43)


def _uia_get_cached_rect(elem: ctypes.c_void_p) -> tuple[int, int, int, int]:
    return _uia_get_rect_at(elem, _UIA_VTBL_CACHED_BOUNDING_RECTANGLE)


def _uia_get_rect_at(elem: ctypes.c_void_p, vtbl_idx: int) -> tuple[int, int, int, int]:
    vtbl = _com_vtbl(elem)
    fn = ctypes.WINFUNCTYPE(
        ctypes.c_long,
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.RECT),
    )(vtbl[vtbl_idx])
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


def _create_uia_instance(
    apartment: int = _COINIT_APARTMENTTHREADED,
) -> ctypes.c_void_p:
    ole32 = ctypes.windll.ole32
    init_hr = int(ole32.CoInitializeEx(None, apartment))
    if init_hr & 0x80000000:
        raise OSError(f"CoInitializeEx failed: 0x{init_hr & 0xFFFFFFFF:08X}")
    clsid = _GUID.from_str(_CLSID_CUIAUTOMATION)
    iid = _GUID.from_str(_IID_IUIAUTOMATION)
    p_uia = ctypes.c_void_p()
    hr = int(ole32.CoCreateInstance(
        ctypes.byref(clsid), None, _CLSCTX_INPROC_SERVER, ctypes.byref(iid), ctypes.byref(p_uia)
    ))
    if hr & 0x80000000 or not p_uia.value:
        _com_release(p_uia)
        ole32.CoUninitialize()
        raise OSError(f"CoCreateInstance(CUIAutomation) failed: 0x{hr & 0xFFFFFFFF:08X}")
    return p_uia


def _uninitialize_uia_thread() -> None:
    ctypes.windll.ole32.CoUninitialize()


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


def _create_uia_cache_request(p_uia: ctypes.c_void_p) -> ctypes.c_void_p:
    vtbl = _com_vtbl(p_uia)
    create = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
    )(vtbl[_UIA_VTBL_CREATE_CACHE_REQUEST])
    cache = ctypes.c_void_p()
    hr = create(p_uia, ctypes.byref(cache))
    if hr != 0 or not cache.value:
        _com_release(cache)
        raise OSError(f"IUIAutomation::CreateCacheRequest failed: 0x{hr & 0xFFFFFFFF:08X}")

    cache_vtbl = _com_vtbl(cache)
    add_property = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int)(
        cache_vtbl[_UIA_VTBL_CACHE_ADD_PROPERTY]
    )
    set_tree_scope = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.c_int
    )(cache_vtbl[_UIA_VTBL_CACHE_PUT_TREE_SCOPE])
    try:
        for property_id in _UIA_PROPERTY_IDS:
            hr = add_property(cache, property_id)
            if hr != 0:
                raise OSError(
                    f"IUIAutomationCacheRequest::AddProperty({property_id}) "
                    f"failed: 0x{hr & 0xFFFFFFFF:08X}"
                )
        hr = set_tree_scope(cache, _UIA_TREE_SCOPE_ELEMENT)
        if hr != 0:
            raise OSError(
                "IUIAutomationCacheRequest::put_TreeScope failed: "
                f"0x{hr & 0xFFFFFFFF:08X}"
            )
    except Exception:
        _com_release(cache)
        raise
    return cache


def _get_control_view_walker(p_uia: ctypes.c_void_p) -> ctypes.c_void_p:
    vtbl = _com_vtbl(p_uia)
    fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(vtbl[14])
    walker = ctypes.c_void_p()
    if fn(p_uia, ctypes.byref(walker)) == 0 and walker.value:
        return walker
    return ctypes.c_void_p()


def _get_walker_condition(walker: ctypes.c_void_p) -> ctypes.c_void_p:
    vtbl = _com_vtbl(walker)
    fn = ctypes.WINFUNCTYPE(
        ctypes.c_long,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    )(vtbl[_UIA_VTBL_WALKER_GET_CONDITION])
    condition = ctypes.c_void_p()
    hr = fn(walker, ctypes.byref(condition))
    if hr != 0 or not condition.value:
        _com_release(condition)
        raise OSError(f"IUIAutomationTreeWalker::get_Condition failed: 0x{hr & 0xFFFFFFFF:08X}")
    return condition


def _find_all_build_cache(
    elem: ctypes.c_void_p,
    condition: ctypes.c_void_p,
    cache: ctypes.c_void_p,
    limit: int,
    tree_scope: int,
) -> list[ctypes.c_void_p]:
    vtbl = _com_vtbl(elem)
    fn = ctypes.WINFUNCTYPE(
        ctypes.c_long,
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    )(vtbl[_UIA_VTBL_ELEMENT_FIND_ALL_BUILD_CACHE])
    array = ctypes.c_void_p()
    hr = fn(elem, tree_scope, condition, cache, ctypes.byref(array))
    if hr != 0 or not array.value:
        _com_release(array)
        raise OSError(f"IUIAutomationElement::FindAllBuildCache failed: 0x{hr & 0xFFFFFFFF:08X}")
    children: list[ctypes.c_void_p] = []
    try:
        array_vtbl = _com_vtbl(array)
        get_length = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)
        )(array_vtbl[_UIA_VTBL_ELEMENT_ARRAY_GET_LENGTH])
        get_element = ctypes.WINFUNCTYPE(
            ctypes.c_long,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_void_p),
        )(array_vtbl[_UIA_VTBL_ELEMENT_ARRAY_GET_ELEMENT])
        length = ctypes.c_int()
        hr = get_length(array, ctypes.byref(length))
        if hr != 0:
            raise OSError(f"IUIAutomationElementArray::get_Length failed: 0x{hr & 0xFFFFFFFF:08X}")
        for index in range(min(int(length.value), max(0, limit))):
            child = ctypes.c_void_p()
            hr = get_element(array, index, ctypes.byref(child))
            if hr != 0 or not child.value:
                _com_release(child)
                raise OSError(
                    f"IUIAutomationElementArray::GetElement({index}) failed: "
                    f"0x{hr & 0xFFFFFFFF:08X}"
                )
            children.append(child)
    except Exception:
        for child in children:
            _com_release(child)
        raise
    finally:
        _com_release(array)
    return children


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


def _win32_child_snapshot(
    hwnd: int,
    title: str,
    proc: str,
    bounds: tuple[int, int, int, int],
    max_controls: int,
    t0: float,
    timeout_s: float = HARD_TIMEOUT_S,
) -> UIASnapshot | None:
    if not IS_WINDOWS:
        return None
    import win32gui  # noqa: PLC0415

    children: list[tuple[int, str, int]] = []
    unsupported_class = False
    timed_out = False
    max_nodes = max(1, max_controls * 6)
    deadline = t0 + timeout_s

    def native_timeout() -> UIASnapshot:
        return UIASnapshot(
            hwnd=hwnd,
            title=title,
            process_name=proc,
            skipped_reason="native_child_snapshot_timeout",
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            backend="timeout",
        )

    def collect(child: int, _extra: Any) -> bool:
        nonlocal unsupported_class, timed_out
        if time.perf_counter() >= deadline:
            timed_out = True
            return False
        class_name = str(win32gui.GetClassName(child) or "").lower()
        if class_name not in _NATIVE_CONTROL_CLASSES:
            unsupported_class = True
            return False
        style = int(win32gui.GetWindowLong(child, -16))
        children.append((int(child), class_name, style))
        return len(children) < max_nodes

    win32gui.EnumChildWindows(int(hwnd), collect, None)
    if timed_out or time.perf_counter() >= deadline:
        return native_timeout()
    if unsupported_class or len(children) >= max_nodes or not children:
        return None

    send_message_timeout = ctypes.windll.user32.SendMessageTimeoutW
    send_message_timeout.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        ctypes.c_size_t,
        ctypes.c_ssize_t,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    send_message_timeout.restype = ctypes.c_ssize_t
    get_window_thread_process_id = ctypes.windll.user32.GetWindowThreadProcessId
    get_window_thread_process_id.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    ]
    get_window_thread_process_id.restype = wintypes.DWORD
    controls: list[UIAControl] = []
    left, top, right, bottom = bounds

    for child, class_name, style in children:
        if not win32gui.IsWindowVisible(child):
            continue
        rect = tuple(int(value) for value in win32gui.GetWindowRect(child))
        if (
            rect[2] <= rect[0]
            or rect[3] <= rect[1]
            or rect[2] <= left
            or rect[0] >= right
            or rect[3] <= top
            or rect[1] >= bottom
        ):
            continue

        is_native_edit = class_name in _NATIVE_EDIT_CLASSES
        control_type = (
            "Button"
            if class_name == "button"
            else "Document"
            if class_name == "document"
            else "Edit"
            if is_native_edit
            else "Text"
        )
        if class_name == "button":
            button_type = style & 0xF
            if button_type == 7:
                continue
            if button_type == 11:
                return None
            control_type = (
                "CheckBox"
                if button_type in (2, 3, 5, 6)
                else "RadioButton"
                if button_type in (4, 9)
                else "Button"
            )

        remaining_ms = int((deadline - time.perf_counter()) * 1000)
        if remaining_ms <= 0:
            return native_timeout()
        owner_pid = wintypes.DWORD()
        if not get_window_thread_process_id(
            wintypes.HWND(child), ctypes.byref(owner_pid)
        ):
            return None
        if int(owner_pid.value) != os.getpid():
            text = str(win32gui.GetWindowText(child) or "").strip()
        else:
            buffer = ctypes.create_unicode_buffer(256)
            result = ctypes.c_size_t()
            sent = send_message_timeout(
                wintypes.HWND(child),
                0x000D,
                len(buffer),
                ctypes.cast(buffer, ctypes.c_void_p).value,
                0x0002,
                min(8, remaining_ms),
                ctypes.byref(result),
            )
            if not sent:
                return native_timeout()
            text = buffer.value.strip()
        if class_name == "button" and not text:
            return None
        if class_name == "static" and not text:
            continue

        toggle_state: Optional[int] = None
        if control_type == "CheckBox":
            remaining_ms = int((deadline - time.perf_counter()) * 1000)
            if remaining_ms <= 0:
                return native_timeout()
            result = ctypes.c_size_t()
            sent = send_message_timeout(
                wintypes.HWND(child),
                0x00F0,
                0,
                0,
                0x0002,
                min(8, remaining_ms),
                ctypes.byref(result),
            )
            if not sent:
                return native_timeout()
            toggle_state = int(result.value)

        center = ((rect[0] + rect[2]) * 0.5, (rect[1] + rect[3]) * 0.5)
        controls.append(
            UIAControl(
                key=f"{control_type}:hwnd-{child}",
                control_type=control_type,
                name="" if is_native_edit else text[:80],
                value=text[:80] if is_native_edit else "",
                rect_px=rect,
                center_norm=px_to_norm(center[0], center[1], bounds),
                enabled=bool(win32gui.IsWindowEnabled(child)),
                toggle_state=toggle_state,
                hwnd=child,
                native_class=class_name,
            )
        )
        if len(controls) >= max_controls:
            break

    if not controls:
        return None
    return UIASnapshot(
        hwnd=hwnd,
        title=title,
        process_name=proc,
        controls=controls,
        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        backend="win32_child",
    )


class UIADeltaTracker:
    """Foreground-only native/UIA snapshotter with privacy guards and silent patterns."""

    def __init__(
        self,
        *,
        max_controls: int = MAX_CONTROLS_DEFAULT,
        timeout_s: float = HARD_TIMEOUT_S,
        cache_ttl_s: float = SNAPSHOT_CACHE_TTL_S,
        privacy_blinder: Optional[PrivacyBlinder] = None,
    ) -> None:
        self.max_controls = max(1, min(80, int(max_controls)))
        self.timeout_s = max(0.2, min(10.0, float(timeout_s)))
        self.cache_ttl_s = max(0.0, float(cache_ttl_s))
        self.privacy_blinder = privacy_blinder or PrivacyBlinder()
        self._last_snapshot: Optional[UIASnapshot] = None
        self._snapshot_cache_lock = threading.Lock()
        self._cached_snapshot: UIASnapshot | None = None
        self._cached_window_key: tuple[int, str, str] | None = None
        self._cached_at = 0.0
        self._cache_generation = 0
        if IS_WINDOWS:
            ensure_dpi_awareness()

    def reset(self) -> None:
        self._last_snapshot = None
        self.invalidate_cache()

    def invalidate_cache(self, hwnd: int | None = None) -> None:
        """Invalidate a cached snapshot, optionally only for one window handle."""
        with self._snapshot_cache_lock:
            self._cache_generation += 1
            if hwnd is None or (
                self._cached_snapshot is not None
                and self._cached_snapshot.hwnd == int(hwnd)
            ):
                self._cached_snapshot = None
                self._cached_window_key = None
                self._cached_at = 0.0

    def _cached_snapshot_for(
        self, key: tuple[int, str, str], started_at: float
    ) -> UIASnapshot | None:
        if self.cache_ttl_s <= 0.0:
            return None
        with self._snapshot_cache_lock:
            if (
                self._cached_snapshot is None
                or self._cached_window_key != key
                or time.monotonic() - self._cached_at > self.cache_ttl_s
            ):
                return None
            snapshot = replace(
                self._cached_snapshot,
                latency_ms=round((time.perf_counter() - started_at) * 1000.0, 2),
                cache_hit=True,
            )
        self._last_snapshot = snapshot
        return snapshot

    def _store_snapshot_cache(
        self,
        key: tuple[int, str, str],
        snapshot: UIASnapshot,
        generation: int,
    ) -> None:
        if self.cache_ttl_s <= 0.0 or snapshot.blocked or snapshot.skipped_reason:
            return
        with self._snapshot_cache_lock:
            if generation != self._cache_generation:
                return
            self._cached_snapshot = replace(snapshot, cache_hit=False)
            self._cached_window_key = key
            self._cached_at = time.monotonic()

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
        """Capture a bounded snapshot; native child reads are fast-pathed, UIA waits up to 3 s."""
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

        cache_key = (target_hwnd, title, proc)
        cached = self._cached_snapshot_for(cache_key, t0)
        if cached is not None:
            return cached
        with self._snapshot_cache_lock:
            cache_generation = self._cache_generation

        if not _UIA_WALK_ACTIVE.acquire(blocking=False):
            return UIASnapshot(
                hwnd=target_hwnd,
                title=title,
                process_name=proc,
                skipped_reason="uia_walk_busy",
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                backend="busy",
            )

        result_box: list[UIASnapshot] = []
        err_box: list[Exception] = []

        def _worker() -> None:
            try:
                if _UIA_COM_LOCK.acquire(timeout=2.5):
                    try:
                        result_box.append(self._walk_hwnd_uia(target_hwnd, title, proc, t0))
                    finally:
                        _UIA_COM_LOCK.release()
                else:
                    result_box.append(UIASnapshot(
                        hwnd=target_hwnd,
                        title=title,
                        process_name=proc,
                        skipped_reason="uia_com_busy",
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                        backend="busy",
                    ))
            except Exception as exc:  # noqa: BLE001
                err_box.append(exc)
            finally:
                _UIA_WALK_ACTIVE.release()

        th = threading.Thread(target=_worker, name="jarvis-uia-walk", daemon=True)
        try:
            th.start()
        except Exception:
            _UIA_WALK_ACTIVE.release()
            raise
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
            self._store_snapshot_cache(cache_key, snap, cache_generation)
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
        native_snapshot = _win32_child_snapshot(
            hwnd, title, proc, bounds, self.max_controls, t0, self.timeout_s
        )
        if native_snapshot is not None:
            return native_snapshot
        controls: list[UIAControl] = []
        p_uia = _create_uia_instance(_COINIT_MULTITHREADED)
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
                    if not walker.value:
                        raise OSError("IUIAutomation::get_ControlViewWalker failed")
                    cache = _create_uia_cache_request(p_uia)
                    try:
                        condition = _get_walker_condition(walker)
                        try:
                            deadline = time.monotonic() + self.timeout_s
                            max_nodes = self.max_controls * 6
                            elements = deque(
                                _find_all_build_cache(
                                    root,
                                    condition,
                                    cache,
                                    max_nodes,
                                    UIA_TREESCOPE_DESCENDANTS,
                                )
                            )
                            try:
                                while elements:
                                    el = elements.popleft()
                                    try:
                                        if (
                                            len(controls) >= self.max_controls
                                            or time.monotonic() > deadline
                                        ):
                                            break
                                        ctype_id = _uia_get_int(
                                            el, _UIA_VTBL_CACHED_CONTROL_TYPE, 0
                                        )
                                        if ctype_id not in INTERACTIVE_TYPES:
                                            continue
                                        if _uia_get_int(
                                            el, _UIA_VTBL_CACHED_IS_OFFSCREEN, 0
                                        ):
                                            continue
                                        rect = _uia_get_cached_rect(el)
                                        if rect[2] <= rect[0] or rect[3] <= rect[1]:
                                            continue
                                        name = _uia_get_str(
                                            el, _UIA_VTBL_CACHED_NAME
                                        ).strip()
                                        aid = _uia_get_str(
                                            el, _UIA_VTBL_CACHED_AUTOMATION_ID
                                        ).strip()
                                        if not name and not aid:
                                            continue
                                        enabled = bool(
                                            _uia_get_int(
                                                el, _UIA_VTBL_CACHED_IS_ENABLED, 1
                                            )
                                        )
                                        value = ""
                                        tog_state: Optional[int] = None
                                        value_pattern_available = False
                                        if ctype_id in (UIA_EDIT, UIA_COMBOBOX, UIA_DOCUMENT):
                                            vpat = _uia_get_pattern(
                                                el, UIA_VALUE_PATTERN_ID, _IID_VALUE_PATTERN
                                            )
                                            if vpat.value:
                                                value_pattern_available = True
                                                try:
                                                    value = _uia_get_str(vpat, 4)[:80]
                                                finally:
                                                    _com_release(vpat)
                                        if ctype_id == UIA_CHECKBOX:
                                            tpat = _uia_get_pattern(
                                                el, UIA_TOGGLE_PATTERN_ID, _IID_TOGGLE_PATTERN
                                            )
                                            if tpat.value:
                                                try:
                                                    tog_state = _uia_get_int(tpat, 4, 0)
                                                finally:
                                                    _com_release(tpat)
                                        cx = (rect[0] + rect[2]) * 0.5
                                        cy = (rect[1] + rect[3]) * 0.5
                                        cn = px_to_norm(cx, cy, bounds)
                                        ctype_name = INTERACTIVE_TYPES[ctype_id]
                                        controls.append(
                                            UIAControl(
                                                key=f"{ctype_name}:{aid or name}",
                                                control_type=ctype_name,
                                                name=name[:80],
                                                automation_id=aid[:64],
                                                value=value,
                                                rect_px=rect,
                                                center_norm=cn,
                                                enabled=enabled,
                                                toggle_state=tog_state,
                                                hwnd=hwnd,
                                                value_pattern_available=value_pattern_available,
                                            )
                                        )
                                        if len(controls) >= self.max_controls:
                                            break
                                    finally:
                                        _com_release(el)
                            finally:
                                while elements:
                                    _com_release(elements.popleft())
                        finally:
                            _com_release(condition)
                    finally:
                        _com_release(cache)
                finally:
                    _com_release(walker)
            finally:
                _com_release(root)
        finally:
            _com_release(p_uia)
            _uninitialize_uia_thread()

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
        root = ctypes.c_void_p()
        cond = ctypes.c_void_p()
        elems: list[ctypes.c_void_p] = []
        matched = ctypes.c_void_p()
        transferred = False
        try:
            root = _element_from_hwnd(p_uia, hwnd)
            if not root.value:
                return (ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p())
            cond = _create_true_condition(p_uia)
            elems = _find_all_descendants(root, cond) if cond.value else []

            target_name = str(name or "").strip().lower()
            target_aid = str(automation_id or "").strip().lower()
            target_ct = str(control_type or "").strip().lower()

            for el in elems:
                ct_name = INTERACTIVE_TYPES.get(_uia_get_int(el, 21, 0), "").lower()
                el_name = _uia_get_str(el, 23).strip().lower()
                el_aid = _uia_get_str(el, 29).strip().lower()
                if (
                    (not target_ct or ct_name == target_ct)
                    and (not target_aid or el_aid == target_aid)
                    and (not target_name or target_name == el_name or target_name in el_name)
                    and (target_name or target_aid)
                ):
                    matched = el
                    break

            if matched.value:
                transferred = True
                return (p_uia, root, matched)
            return (ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p())
        finally:
            _com_release(cond)
            for el in elems:
                if not transferred or el.value != matched.value:
                    _com_release(el)
            if not transferred:
                _com_release(root)
                _com_release(p_uia)
                _uninitialize_uia_thread()

    @_serialized_uia_com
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
                        self.invalidate_cache(target_hwnd)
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
                        self.invalidate_cache(target_hwnd)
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
                        self.invalidate_cache(target_hwnd)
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
            _uninitialize_uia_thread()

    def _win32_bg_set_text(
        self, hwnd: int, text: str, *, control_hwnd: int | None = None
    ) -> bool:
        """Set a uniquely identified native edit control without stealing focus."""
        try:
            import win32gui  # noqa: PLC0415
            import win32process  # noqa: PLC0415

            targets: list[int] = []
            if control_hwnd:
                child = int(control_hwnd)
                if (
                    not win32gui.IsWindow(child)
                    or not win32gui.IsChild(int(hwnd), child)
                    or str(win32gui.GetClassName(child) or "").casefold()
                    not in _NATIVE_EDIT_CLASSES
                    or win32process.GetWindowThreadProcessId(int(hwnd))[1]
                    != win32process.GetWindowThreadProcessId(child)[1]
                ):
                    return False
                targets.append(child)
            else:
                def _enum_ch(ch: int, _extra: Any) -> bool:
                    cls = str(win32gui.GetClassName(ch) or "").casefold()
                    if cls in _NATIVE_EDIT_CLASSES:
                        targets.append(int(ch))
                    return True

                win32gui.EnumChildWindows(int(hwnd), _enum_ch, None)
            if len(targets) != 1:
                return False

            buffer = ctypes.create_unicode_buffer(str(text or ""))
            result = ctypes.c_size_t()
            send_message_timeout = ctypes.windll.user32.SendMessageTimeoutW
            send_message_timeout.argtypes = [
                wintypes.HWND,
                wintypes.UINT,
                ctypes.c_size_t,
                ctypes.c_ssize_t,
                wintypes.UINT,
                wintypes.UINT,
                ctypes.POINTER(ctypes.c_size_t),
            ]
            send_message_timeout.restype = ctypes.c_ssize_t
            sent = send_message_timeout(
                wintypes.HWND(targets[0]),
                0x000C,
                0,
                ctypes.cast(buffer, ctypes.c_void_p).value,
                0x0002,
                100,
                ctypes.byref(result),
            )
            return bool(sent)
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
        control_hwnd: Optional[int] = None,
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
        if (name or automation_id or control_type) and _UIA_COM_LOCK.acquire(timeout=1.0):
            p_uia = root = elem = ctypes.c_void_p()
            try:
                p_uia, root, elem = self._find_matching_element(
                    target_hwnd, name=name, automation_id=automation_id, control_type=control_type
                )
                if elem.value:
                    try:
                        vpat = _uia_get_pattern(elem, UIA_VALUE_PATTERN_ID, _IID_VALUE_PATTERN)
                        if vpat.value:
                            try:
                                bstr = _sys_alloc_string(str(text or ""))
                                if bstr.value:
                                    try:
                                        vtbl = _com_vtbl(vpat)
                                        hr = ctypes.WINFUNCTYPE(
                                            ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p
                                        )(vtbl[3])(vpat, bstr)
                                    finally:
                                        _sys_free_string(bstr)
                                else:
                                    hr = -1
                                if hr == 0:
                                    self.invalidate_cache(target_hwnd)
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
                        _uninitialize_uia_thread()
            finally:
                _UIA_COM_LOCK.release()

        # Silent Win32 WM_SETTEXT fallback for background Notepad/Edit/RichEdit controls
        if self._win32_bg_set_text(
            target_hwnd, str(text or ""), control_hwnd=control_hwnd
        ):
            self.invalidate_cache(target_hwnd)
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

    @_serialized_uia_com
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
                if hr == 0:
                    self.invalidate_cache(target_hwnd)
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
            _uninitialize_uia_thread()

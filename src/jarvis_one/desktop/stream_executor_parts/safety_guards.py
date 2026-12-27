"""Delete-only and destructive-hotkey confirmation guards for stream_executor."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from jarvis_one.platform.warm_workers import check_delete_guard

def _is_delete_hotkey(keys: Sequence[str]) -> bool:
    low = {str(k).strip().lower() for k in keys}
    return ("shift" in low or "lshift" in low or "rshift" in low) and ("delete" in low or "del" in low)


def _is_sas_hotkey(keys: Sequence[str]) -> bool:
    low = {str(k).strip().lower() for k in keys}
    has_ctrl = bool({"ctrl", "control", "lctrl", "rctrl"} & low)
    has_alt = bool({"alt", "menu", "lalt", "ralt"} & low)
    has_del = bool({"delete", "del"} & low)
    return has_ctrl and has_alt and has_del


def _needs_delete_confirm(action: dict[str, Any]) -> tuple[bool, str]:
    """Enforce synchronous delete-only [y/N] confirmation invariant across verbs."""
    op = action.get("op", "")
    if op == "confirm":
        return True, str(action.get("prompt") or "Confirm sensitive delete action? [y/N]")
    if op == "hotkey" and _is_sas_hotkey(action.get("keys") or []):
        return True, "BLOCKED: Ctrl+Alt+Del system interrupt hotkey is disallowed"
    if op == "hotkey" and _is_delete_hotkey(action.get("keys") or []):
        return True, "Permanent Shift+Delete hotkey detected; confirm [y/N]?"
    # Check shell/python payloads if passed via optional API shortcut
    for key in ("command", "cmd", "script", "code"):
        val = action.get(key)
        if val:
            kind = "python" if key in ("script", "code") else "shell"
            guard = check_delete_guard(str(val), kind=kind)
            if guard.get("blocked"):
                return True, f"BLOCKED: {guard.get('reason')}"
            if guard.get("delete_detected"):
                return True, str(guard.get("reason") or "Delete operation requires [y/N]")
    return False, ""



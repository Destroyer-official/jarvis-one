"""Windows global hotkey Command Bar (`Ctrl+Alt+J`) and Global Kill Switch (`Ctrl+Alt+K`).

Zero external dependencies beyond stdlib (`tkinter`, `ctypes`) + `httpx`.
Communicates directly with the local JARVIS ONE HTTP gateway (`127.0.0.1:8000`).
"""

from __future__ import annotations

import os
import sys
import threading
from typing import Any, Optional

import httpx

HOTKEY_COMMAND_BAR_ID = 101  # Ctrl + Alt + J
HOTKEY_KILL_ALL_ID = 102     # Ctrl + Alt + K
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
VK_J = 0x4A
VK_K = 0x4B
WM_HOTKEY = 0x0312


def _resolve_gateway_token(explicit_token: Optional[str] = None) -> str:
    if explicit_token:
        return str(explicit_token).strip()
    return str(
        os.environ.get("JARVIS_GATEWAY_TOKEN")
        or os.environ.get("JARVIS__GATEWAY__AUTH_TOKEN")
        or ""
    ).strip()


def _headers(token: Optional[str] = None) -> dict[str, str]:
    tok = _resolve_gateway_token(token)
    return {"Authorization": f"Bearer {tok}"} if tok else {}


def dispatch_goal(
    goal: str,
    *,
    gateway_url: str = "http://127.0.0.1:8000",
    session_id: str = "hotkey-bar",
    token: Optional[str] = None,
    transport: Any = None,
) -> dict[str, Any]:
    """Send a goal from the Command Bar to `/api/chat` in autonomous mode."""
    text = str(goal or "").strip()
    if not text:
        return {"ok": False, "error": "empty goal"}
    url = gateway_url.rstrip("/") + "/api/chat"
    payload = {
        "session_id": session_id,
        "message": text,
        "mode": "auto",
        "auto_approve_caution": True,
        "approved_dangerous": True,
    }
    client_kwargs: dict[str, Any] = {"timeout": 120.0}
    if transport is not None:
        client_kwargs["transport"] = transport
    with httpx.Client(**client_kwargs) as client:
        resp = client.post(url, json=payload, headers=_headers(token))
        resp.raise_for_status()
        return {"ok": True, "data": resp.json()}


def trigger_kill_all(
    *,
    gateway_url: str = "http://127.0.0.1:8000",
    token: Optional[str] = None,
    transport: Any = None,
) -> dict[str, Any]:
    """Trigger `/api/agent/kill_all` to stop every running/pending task."""
    url = gateway_url.rstrip("/") + "/api/agent/kill_all"
    client_kwargs: dict[str, Any] = {"timeout": 10.0}
    if transport is not None:
        client_kwargs["transport"] = transport
    with httpx.Client(**client_kwargs) as client:
        resp = client.post(url, json={}, headers=_headers(token))
        resp.raise_for_status()
        return {"ok": True, "data": resp.json()}


def run_hotkey_bar(*, gateway_url: str = "http://127.0.0.1:8000") -> int:
    """Launch the background Command Bar popup (Ctrl+Alt+J) & Kill Switch (Ctrl+Alt+K)."""
    import tkinter as tk

    root = tk.Tk()
    root.title("JARVIS ONE Command Bar")
    root.attributes("-topmost", True)
    root.geometry("620x190+240+180")
    root.configure(bg="#09101f")
    root.withdraw()

    status_var = tk.StringVar(value="Ready (Ctrl+Alt+J open · Ctrl+Alt+K Kill All)")
    tk.Label(
        root,
        text="JARVIS ONE · Autonomous Command Bar",
        fg="#5eead4",
        bg="#09101f",
        font=("Segoe UI", 10, "bold"),
    ).pack(anchor="w", padx=12, pady=(10, 4))

    entry = tk.Entry(
        root,
        bg="#111a2e",
        fg="#f8fafc",
        insertbackground="#5eead4",
        font=("Segoe UI", 12),
        relief="flat",
    )
    entry.pack(fill="x", padx=12, pady=6, ipady=6)

    out_label = tk.Label(
        root,
        textvariable=status_var,
        fg="#cbd5e1",
        bg="#09101f",
        anchor="w",
        justify="left",
        wraplength=590,
        font=("Segoe UI", 9),
    )
    out_label.pack(fill="both", expand=True, padx=12, pady=(2, 8))

    def _toggle() -> None:
        if root.state() == "withdrawn":
            root.deiconify()
            root.lift()
            entry.focus_force()
        else:
            root.withdraw()

    def _run_kill() -> None:
        def _worker() -> None:
            try:
                res = trigger_kill_all(gateway_url=gateway_url)
                cnt = (res.get("data") or {}).get("cancelled_count", 0)
                root.after(0, lambda: status_var.set(f"Kill Switch triggered: stopped {cnt} active run(s)."))
            except Exception as exc:  # noqa: BLE001
                root.after(0, lambda: status_var.set(f"Kill failed: {exc}"))

        threading.Thread(target=_worker, daemon=True).start()

    def _submit(_ev: Any = None) -> None:
        goal = entry.get().strip()
        if not goal:
            return
        entry.delete(0, tk.END)
        status_var.set(f"Running: {goal[:60]}…")

        def _worker() -> None:
            try:
                res = dispatch_goal(goal, gateway_url=gateway_url)
                ans = str((res.get("data") or {}).get("response") or "Done.").strip()
                root.after(0, lambda: status_var.set(ans[:240]))
            except Exception as exc:  # noqa: BLE001
                root.after(0, lambda: status_var.set(f"Error: {exc}"))

        threading.Thread(target=_worker, daemon=True).start()

    entry.bind("<Return>", _submit)
    root.bind("<Escape>", lambda _e: root.withdraw())

    if sys.platform == "win32":
        def _hotkey_loop() -> None:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            user32.RegisterHotKey(None, HOTKEY_COMMAND_BAR_ID, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_J)
            user32.RegisterHotKey(None, HOTKEY_KILL_ALL_ID, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_K)
            msg = wintypes.MSG()
            try:
                while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                    if msg.message == WM_HOTKEY:
                        if msg.wParam == HOTKEY_COMMAND_BAR_ID:
                            root.after(0, _toggle)
                        elif msg.wParam == HOTKEY_KILL_ALL_ID:
                            root.after(0, _run_kill)
            finally:
                user32.UnregisterHotKey(None, HOTKEY_COMMAND_BAR_ID)
                user32.UnregisterHotKey(None, HOTKEY_KILL_ALL_ID)

        threading.Thread(target=_hotkey_loop, daemon=True).start()
    else:
        _toggle()

    root.mainloop()
    return 0

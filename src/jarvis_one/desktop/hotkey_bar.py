"""Skydive-style draggable floating pill bar for JARVIS ONE Hyperdrive.

Features:
  * Compact top-center floating pill draggable with snap to top-left / top-center / top-right.
  * Configurable global toggle shortcut (default ``Ctrl+Space`` or ``Alt+Space``),
    global Kill Switch (``Ctrl+Alt+K``), and optional mic toggle (``Alt+D``).
  * **Keep Focus in Bar** toggle (`keep_focus=True` default for silent API/UIA/Playwright runs)
    so the user can keep typing live steering instructions without losing keyboard focus.
  * Clean lifecycle controls:
      - **Stop**: ends the active task without closing the bar.
      - **`X` (or toggle shortcut)**: minimizes/hides the bar without quitting JARVIS.
      - **Tray right-click → Quit** (or pill context menu Quit): shuts down the bar cleanly.
  * Independent **Action Speed** (`deliberate` | `balanced` | `fast`) and
    **Model Speed** (`fast_burst` | `balanced` | `deep`) settings.
  * Optional **Mic Toggle** (OFF by default — zero background CPU/RAM when muted) using
    local `stt_sherpa` (Moonshine) / `stt_indic` VAD adapter with optional early step-1
    intent dispatch on confident partial transcripts.
  * Draft protection hook (`is_input_focused()`) passed to `HumanInterruptHook` so
    `Esc×2` hard-stop is ignored while the cursor is focused inside the bar text input.
"""

from __future__ import annotations

import os
import sys
import threading
from dataclasses import dataclass
from typing import Any, Callable, Optional

import httpx

HOTKEY_COMMAND_BAR_ID = 101  # Ctrl+Space / Alt+Space (configurable)
HOTKEY_KILL_ALL_ID = 102     # Ctrl + Alt + K
HOTKEY_MIC_TOGGLE_ID = 103   # Alt + D

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
VK_SPACE = 0x20
VK_D = 0x44
VK_J = 0x4A
VK_K = 0x4B
WM_HOTKEY = 0x0312

DOCK_POSITIONS = ("top-left", "top-center", "top-right")
ACTION_SPEEDS = ("deliberate", "balanced", "fast")
MODEL_SPEEDS = ("fast_burst", "balanced", "deep")
DESKTOP_MODES = ("dry_run", "background", "drive", "guide")


def parse_toggle_shortcut(spec: str) -> tuple[int, int]:
    """Parse shortcut string like 'ctrl+space', 'alt+space', or 'ctrl+alt+j' -> (mods, vk)."""
    parts = [p.strip().lower() for p in str(spec or "ctrl+space").replace("-", "+").split("+") if p.strip()]
    mods = MOD_NOREPEAT
    vk = VK_SPACE
    for p in parts:
        if p in ("ctrl", "control"):
            mods |= MOD_CONTROL
        elif p == "alt":
            mods |= MOD_ALT
        elif p == "shift":
            mods |= MOD_SHIFT
        elif p == "space":
            vk = VK_SPACE
        elif len(p) == 1 and p.isalpha():
            vk = ord(p.upper())
    return mods, vk


def compute_dock_geometry(
    x_center: int,
    screen_w: int,
    bar_w: int = 680,
    bar_h: int = 112,
    top_margin: int = 12,
) -> tuple[str, int, int]:
    """Snap a dragged floating pill cleanly to top-left, top-center, or top-right."""
    third = max(1, screen_w) / 3.0
    if x_center < third:
        return "top-left", 16, top_margin
    if x_center > 2.0 * third:
        return "top-right", max(16, screen_w - bar_w - 16), top_margin
    return "top-center", max(16, (screen_w - bar_w) // 2), top_margin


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
    approved_dangerous: bool = False,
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
        "approved_dangerous": bool(approved_dangerous),
    }
    client_kwargs: dict[str, Any] = {"timeout": 120.0}
    if transport is not None:
        client_kwargs["transport"] = transport
    with httpx.Client(**client_kwargs) as client:
        resp = client.post(url, json=payload, headers=_headers(token))
        resp.raise_for_status()
        return {"ok": True, "data": resp.json()}


def dispatch_steer(
    instruction: str,
    *,
    gateway_url: str = "http://127.0.0.1:8000",
    token: Optional[str] = None,
    transport: Any = None,
) -> dict[str, Any]:
    """Push a live mid-task redirect to `/api/desktop/steer` without killing the session."""
    text = str(instruction or "").strip()
    if not text:
        return {"ok": False, "error": "empty steer"}
    url = gateway_url.rstrip("/") + "/api/desktop/steer"
    client_kwargs: dict[str, Any] = {"timeout": 10.0}
    if transport is not None:
        client_kwargs["transport"] = transport
    with httpx.Client(**client_kwargs) as client:
        resp = client.post(url, json={"instruction": text}, headers=_headers(token))
        resp.raise_for_status()
        return {"ok": True, "data": resp.json()}


def dispatch_control(
    action: str,
    *,
    extra: Optional[dict[str, Any]] = None,
    gateway_url: str = "http://127.0.0.1:8000",
    token: Optional[str] = None,
    transport: Any = None,
) -> dict[str, Any]:
    """Send control action (`pause` | `resume` | `stop` | `clear_annotations` | `set_speed`)."""
    url = gateway_url.rstrip("/") + "/api/desktop/control"
    payload = {"action": str(action or "").strip().lower()}
    if extra:
        payload.update(extra)
    client_kwargs: dict[str, Any] = {"timeout": 10.0}
    if transport is not None:
        client_kwargs["transport"] = transport
    with httpx.Client(**client_kwargs) as client:
        resp = client.post(url, json=payload, headers=_headers(token))
        resp.raise_for_status()
        return {"ok": True, "data": resp.json()}


def dispatch_undo(
    run_id: str = "latest",
    *,
    gateway_url: str = "http://127.0.0.1:8000",
    token: Optional[str] = None,
    transport: Any = None,
) -> dict[str, Any]:
    """Trigger 1-click transactional rollback via `POST /api/agent/undo/{run_id}`."""
    url = gateway_url.rstrip("/") + f"/api/agent/undo/{run_id}"
    client_kwargs: dict[str, Any] = {"timeout": 15.0}
    if transport is not None:
        client_kwargs["transport"] = transport
    with httpx.Client(**client_kwargs) as client:
        resp = client.post(url, json={}, headers=_headers(token))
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


@dataclass
class FloatingBarState:
    """Headless state controller for the floating bar (testable without Tk display)."""

    dock: str = "top-center"
    mode: str = "background"  # dry_run | background | drive | guide
    keep_focus: bool = True
    action_speed: str = "balanced"
    model_speed: str = "balanced"
    mic_enabled: bool = False  # Strictly OFF by default (0% idle CPU/RAM)
    task_running: bool = False
    paused: bool = False
    input_focused: bool = False
    draft_text: str = ""
    toggle_shortcut: str = "ctrl+space"

    def is_input_focused(self) -> bool:
        return bool(self.input_focused)

    def toggle_mic(self) -> bool:
        self.mic_enabled = not self.mic_enabled
        return self.mic_enabled

    def set_action_speed(self, speed: str) -> str:
        s = str(speed or "").strip().lower()
        self.action_speed = s if s in ACTION_SPEEDS else "balanced"
        return self.action_speed

    def set_model_speed(self, speed: str) -> str:
        s = str(speed or "").strip().lower()
        self.model_speed = s if s in MODEL_SPEEDS else "balanced"
        return self.model_speed


class OptionalVoiceBridge:
    """Zero-idle-cost optional local STT bridge (Moonshine `stt_sherpa` / `stt_indic`)."""

    def __init__(
        self,
        *,
        on_transcript: Optional[Callable[[str, bool], None]] = None,
        on_early_intent: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.active = False
        self.on_transcript = on_transcript
        self.on_early_intent = on_early_intent
        self._backend = "inactive"
        self._thread: Optional[threading.Thread] = None

    @property
    def backend(self) -> str:
        return self._backend

    def handle_partial(self, text: str, *, confidence: float = 0.0) -> bool:
        """Optionally dispatch early step-1 intent (e.g. launch/focus) on confident partial text."""
        cleaned = str(text or "").strip()
        if not cleaned:
            return False
        if self.on_transcript is not None:
            self.on_transcript(cleaned, False)
        return self._dispatch_early_intent(cleaned, confidence)

    def _dispatch_early_intent(self, text: str, confidence: float) -> bool:
        cleaned = str(text or "").strip()
        if not cleaned:
            return False
        if confidence >= 0.85 and self.on_early_intent is not None:
            first_word = cleaned.lower().split(" ", 1)[0]
            if first_word in ("open", "launch", "focus", "switch", "show"):
                self.on_early_intent(cleaned)
                return True
        return False

    def start(self) -> dict[str, Any]:
        """Activate local STT capture thread lazily ONLY when mic toggle is turned ON."""
        if self.active:
            return {"ok": True, "backend": self._backend}
        chosen = "unavailable"
        try:
            import importlib.util  # noqa: PLC0415

            if importlib.util.find_spec("sounddevice") and importlib.util.find_spec("jarvis_one.plugins.stt_sherpa.plugin"):
                chosen = "moonshine-base-en-int8"
            elif importlib.util.find_spec("sounddevice") and importlib.util.find_spec("jarvis_one.plugins.stt_indic.plugin"):
                chosen = "stt_indic"
        except Exception:  # noqa: BLE001
            chosen = "unavailable"
        self._backend = chosen
        if chosen == "unavailable":
            self.active = False
            return {"ok": False, "backend": chosen, "reason": "Install sounddevice + local STT weights to enable mic."}
        self.active = True
        self._thread = threading.Thread(target=self._audio_loop, name="jarvis-voice-bridge", daemon=True)
        self._thread.start()
        return {"ok": True, "backend": chosen}

    def _audio_loop(self) -> None:
        """Minimal RMS-gated local VAD capture loop feeding stt_sherpa/stt_indic (0% idle when stopped)."""
        try:
            import numpy as np  # noqa: PLC0415
            import sounddevice as sd  # type: ignore[import-not-found]  # noqa: PLC0415

            sr = 16000
            chunk_samples = int(sr * 0.25)
            buf: list[np.ndarray] = []
            speech_frames = 0
            silence_frames = 0
            with sd.InputStream(samplerate=sr, channels=1, dtype="float32", blocksize=chunk_samples) as stream:
                while self.active:
                    data, _overflow = stream.read(chunk_samples)
                    mono = np.asarray(data[:, 0], dtype=np.float32)
                    rms = float(np.sqrt(np.mean(mono * mono))) if mono.size else 0.0
                    if rms > 0.015:
                        buf.append(mono.copy())
                        speech_frames += 1
                        silence_frames = 0
                    elif speech_frames > 0:
                        buf.append(mono.copy())
                        silence_frames += 1
                        if silence_frames >= 3:
                            audio = np.concatenate(buf)
                            buf.clear()
                            speech_frames = 0
                            silence_frames = 0
                            self._transcribe_buffer(audio, sr)
        except Exception:  # noqa: BLE001
            self.active = False

    def _transcribe_buffer(self, audio: Any, sample_rate: int) -> None:
        try:
            if self._backend == "moonshine-base-en-int8":
                from jarvis_one.plugins.stt_sherpa.plugin import SherpaSTTPlugin  # noqa: PLC0415

                plug = SherpaSTTPlugin()
                if hasattr(plug, "transcribe_array"):
                    res = plug.transcribe_array(audio, sample_rate=sample_rate)
                    txt = str((res or {}).get("text") or "").strip()
                    if txt:
                        if self.on_transcript is not None:
                            self.on_transcript(txt, True)
                        self._dispatch_early_intent(txt, confidence=0.9)
        except Exception:  # noqa: BLE001
            pass

    def stop(self) -> None:
        self.active = False
        self._backend = "inactive"
        if self._thread is not None:
            self._thread.join(timeout=0.6)
            self._thread = None


def run_hotkey_bar(
    *,
    gateway_url: str = "http://127.0.0.1:8000",
    toggle_shortcut: str = "ctrl+space",
    keep_focus: bool = True,
    action_speed: str = "balanced",
    model_speed: str = "balanced",
) -> int:
    """Launch the draggable Skydive-style floating pill bar with tray & optional mic."""
    import tkinter as tk

    state = FloatingBarState(
        dock="top-center",
        keep_focus=bool(keep_focus),
        action_speed=action_speed if action_speed in ACTION_SPEEDS else "balanced",
        model_speed=model_speed if model_speed in MODEL_SPEEDS else "balanced",
        mic_enabled=False,
        toggle_shortcut=toggle_shortcut,
    )

    bar_w, bar_h = 720, 112
    root = tk.Tk()
    root.title("JARVIS ONE Floating Bar")
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    root.configure(bg="#09101f", highlightthickness=1, highlightbackground="#14b8a6")
    sw = root.winfo_screenwidth()
    _dock, gx, gy = compute_dock_geometry(sw // 2, sw, bar_w, bar_h)
    root.geometry(f"{bar_w}x{bar_h}+{gx}+{gy}")
    root.withdraw()

    status_var = tk.StringVar(value=f"Ready ({toggle_shortcut} toggle · Alt+D mic · Ctrl+Alt+K stop)")
    keep_focus_var = tk.BooleanVar(value=state.keep_focus)
    mode_var = tk.StringVar(value=state.mode)
    action_speed_var = tk.StringVar(value=state.action_speed)
    model_speed_var = tk.StringVar(value=state.model_speed)

    # Top drag header with controls
    header = tk.Frame(root, bg="#0b1426", cursor="fleur")
    header.pack(fill="x", padx=2, pady=(2, 0))
    title_lbl = tk.Label(header, text="● JARVIS Hyperdrive", fg="#5eead4", bg="#0b1426", font=("Segoe UI", 9, "bold"))
    title_lbl.pack(side="left", padx=8, pady=3)

    # Drag-and-snap to top-left / top-center / top-right
    drag_offset = {"x": 0, "y": 0}

    def _drag_start(ev: Any) -> None:
        drag_offset["x"] = ev.x_root - root.winfo_x()
        drag_offset["y"] = ev.y_root - root.winfo_y()

    def _drag_move(ev: Any) -> None:
        root.geometry(f"+{ev.x_root - drag_offset['x']}+{max(4, ev.y_root - drag_offset['y'])}")

    def _drag_end(ev: Any) -> None:
        dock, nx, ny = compute_dock_geometry(root.winfo_x() + bar_w // 2, sw, bar_w, bar_h)
        state.dock = dock
        root.geometry(f"{bar_w}x{bar_h}+{nx}+{ny}")

    for w in (header, title_lbl):
        w.bind("<ButtonPress-1>", _drag_start)
        w.bind("<B1-Motion>", _drag_move)
        w.bind("<ButtonRelease-1>", _drag_end)

    def _sync_speeds(*_args: Any) -> None:
        state.set_action_speed(action_speed_var.get())
        state.set_model_speed(model_speed_var.get())
        threading.Thread(
            target=lambda: dispatch_control(
                "set_speed",
                extra={"action_speed": state.action_speed, "model_speed": state.model_speed},
                gateway_url=gateway_url,
            ),
            daemon=True,
        ).start()

    def _toggle_mic() -> None:
        on = state.toggle_mic()
        if on:
            res = voice.start()
            if res.get("ok"):
                mic_btn.configure(text="Mic ON", fg="#09101f", bg="#34d399")
                status_var.set(f"Mic active ({res.get('backend')}) — Alt+D to mute")
            else:
                state.mic_enabled = False
                mic_btn.configure(text="Mic OFF", fg="#94a3b8", bg="#111a2e")
                status_var.set("Mic unavailable (missing sounddevice/STT weights) — staying text-only")
        else:
            voice.stop()
            mic_btn.configure(text="Mic OFF", fg="#94a3b8", bg="#111a2e")
            status_var.set("Mic muted (0% idle CPU)")

    def _run_stop() -> None:
        state.task_running = False
        state.paused = False

        def _worker() -> None:
            try:
                dispatch_control("stop", gateway_url=gateway_url)
            except Exception:  # noqa: BLE001
                try:
                    trigger_kill_all(gateway_url=gateway_url)
                except Exception:  # noqa: BLE001
                    pass
            root.after(0, lambda: status_var.set("Stopped active task (bar stays open)."))

        threading.Thread(target=_worker, daemon=True).start()

    def _run_resume() -> None:
        state.paused = False
        threading.Thread(target=lambda: dispatch_control("resume", gateway_url=gateway_url), daemon=True).start()
        status_var.set("Resumed.")

    def _hide_bar() -> None:
        state.input_focused = False
        root.withdraw()

    def _quit_bar() -> None:
        voice.stop()
        root.quit()
        root.destroy()

    def _run_undo() -> None:
        threading.Thread(
            target=lambda: dispatch_undo("latest", gateway_url=gateway_url),
            daemon=True,
        ).start()
        status_var.set("Undo triggered for latest run.")

    # Right-side lifecycle buttons
    tk.Button(header, text="×", command=_hide_bar, bg="#0b1426", fg="#94a3b8", relief="flat", width=3).pack(side="right", padx=2)
    tk.Button(header, text="Stop", command=_run_stop, bg="#7f1d1d", fg="#fecaca", relief="flat", padx=6).pack(side="right", padx=3, pady=2)
    tk.Button(header, text="Undo", command=_run_undo, bg="#1e293b", fg="#fbbf24", relief="flat", padx=6).pack(side="right", padx=2, pady=2)
    tk.Button(header, text="Resume", command=_run_resume, bg="#0f766e", fg="#ccfbf1", relief="flat", padx=6).pack(side="right", padx=2, pady=2)
    mic_btn = tk.Button(header, text="Mic OFF", command=_toggle_mic, bg="#111a2e", fg="#94a3b8", relief="flat", padx=6)
    mic_btn.pack(side="right", padx=3, pady=2)

    kf_chk = tk.Checkbutton(
        header,
        text="Keep Focus",
        variable=keep_focus_var,
        command=lambda: setattr(state, "keep_focus", bool(keep_focus_var.get())),
        bg="#0b1426",
        fg="#cbd5e1",
        selectcolor="#111a2e",
        activebackground="#0b1426",
        font=("Segoe UI", 8),
    )
    kf_chk.pack(side="right", padx=4)

    def _sync_mode(*_args: Any) -> None:
        state.mode = mode_var.get()
        threading.Thread(
            target=lambda: dispatch_control("set_mode", extra={"mode": state.mode}, gateway_url=gateway_url),
            daemon=True,
        ).start()

    # Compact 4-mode & decoupled speed menus
    mode_menu = tk.OptionMenu(header, mode_var, *DESKTOP_MODES, command=_sync_mode)
    mode_menu.configure(bg="#111a2e", fg="#fbbf24", highlightthickness=0, relief="flat", font=("Segoe UI", 8))
    mode_menu.pack(side="right", padx=2)
    a_menu = tk.OptionMenu(header, action_speed_var, *ACTION_SPEEDS, command=_sync_speeds)
    a_menu.configure(bg="#111a2e", fg="#5eead4", highlightthickness=0, relief="flat", font=("Segoe UI", 8))
    a_menu.pack(side="right", padx=2)
    m_menu = tk.OptionMenu(header, model_speed_var, *MODEL_SPEEDS, command=_sync_speeds)
    m_menu.configure(bg="#111a2e", fg="#93c5fd", highlightthickness=0, relief="flat", font=("Segoe UI", 8))
    m_menu.pack(side="right", padx=2)

    # Right-click context menu (Tray -> Quit equivalent even without pystray)
    ctx_menu = tk.Menu(root, tearoff=0, bg="#0f172a", fg="#f8fafc")
    ctx_menu.add_command(label="Clear Annotations", command=lambda: threading.Thread(target=lambda: dispatch_control("clear_annotations", gateway_url=gateway_url), daemon=True).start())
    ctx_menu.add_command(label="Minimize Bar", command=_hide_bar)
    ctx_menu.add_separator()
    ctx_menu.add_command(label="Quit Desktop Bar", command=_quit_bar)
    header.bind("<Button-3>", lambda ev: ctx_menu.tk_popup(ev.x_root, ev.y_root))

    # Input row
    entry = tk.Entry(
        root,
        bg="#111a2e",
        fg="#f8fafc",
        insertbackground="#5eead4",
        font=("Segoe UI", 11),
        relief="flat",
    )
    entry.pack(fill="x", padx=10, pady=(6, 2), ipady=5)
    entry.bind("<FocusIn>", lambda _e: setattr(state, "input_focused", True))
    entry.bind("<FocusOut>", lambda _e: setattr(state, "input_focused", False))

    status_lbl = tk.Label(root, textvariable=status_var, fg="#cbd5e1", bg="#09101f", anchor="w", font=("Segoe UI", 8))
    status_lbl.pack(fill="x", padx=10, pady=(0, 6))

    voice = OptionalVoiceBridge(
        on_transcript=lambda txt, _final: root.after(0, lambda: (entry.delete(0, tk.END), entry.insert(0, txt))),
    )

    def _toggle() -> None:
        if root.state() == "withdrawn":
            root.deiconify()
            root.lift()
            entry.focus_force()
            state.input_focused = True
        else:
            _hide_bar()

    def _submit(_ev: Any = None) -> None:
        text = entry.get().strip()
        if not text:
            return
        entry.delete(0, tk.END)
        if state.task_running:
            status_var.set(f"Steering: {text[:64]}")
            threading.Thread(target=lambda: dispatch_steer(text, gateway_url=gateway_url), daemon=True).start()
            if state.keep_focus:
                entry.focus_force()
            return
        state.task_running = True
        status_var.set(f"Running: {text[:64]}…")

        def _worker() -> None:
            try:
                res = dispatch_goal(text, gateway_url=gateway_url)
                ans = str((res.get("data") or {}).get("response") or "Done.").strip()
                root.after(0, lambda: status_var.set(ans[:160]))
            except Exception as exc:  # noqa: BLE001
                root.after(0, lambda: status_var.set(f"Error: {exc}"))
            finally:
                state.task_running = False

        threading.Thread(target=_worker, daemon=True).start()
        if state.keep_focus:
            entry.focus_force()

    entry.bind("<Return>", _submit)
    # Single Esc minimizes bar ONLY if input empty (draft protection keeps typed text safe!)
    entry.bind("<Escape>", lambda _e: _hide_bar() if not entry.get().strip() else status_var.set("Draft preserved (clear text or press shortcut to hide)."))

    # Optional system tray right-click -> Quit if pystray + Pillow available
    tray_icon = None
    try:
        import pystray  # type: ignore[import-not-found]  # noqa: PLC0415
        from PIL import Image, ImageDraw  # noqa: PLC0415

        img = Image.new("RGB", (32, 32), (9, 16, 31))
        d = ImageDraw.Draw(img)
        d.ellipse((6, 6, 26, 26), fill=(0, 230, 180))
        tray_menu = pystray.Menu(
            pystray.MenuItem("Toggle Bar", lambda: root.after(0, _toggle)),
            pystray.MenuItem("Stop Active Task", lambda: root.after(0, _run_stop)),
            pystray.MenuItem("Quit", lambda: root.after(0, _quit_bar)),
        )
        tray_icon = pystray.Icon("jarvis_bar", img, "JARVIS ONE", tray_menu)
        threading.Thread(target=tray_icon.run, daemon=True).start()
    except Exception:  # noqa: BLE001
        tray_icon = None

    if sys.platform == "win32":
        def _hotkey_loop() -> None:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            mods, vk = parse_toggle_shortcut(toggle_shortcut)
            user32.RegisterHotKey(None, HOTKEY_COMMAND_BAR_ID, mods, vk)
            user32.RegisterHotKey(None, HOTKEY_KILL_ALL_ID, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_K)
            user32.RegisterHotKey(None, HOTKEY_MIC_TOGGLE_ID, MOD_ALT | MOD_NOREPEAT, VK_D)
            msg = wintypes.MSG()
            try:
                while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                    if msg.message == WM_HOTKEY:
                        if msg.wParam == HOTKEY_COMMAND_BAR_ID:
                            root.after(0, _toggle)
                        elif msg.wParam == HOTKEY_KILL_ALL_ID:
                            root.after(0, _run_stop)
                        elif msg.wParam == HOTKEY_MIC_TOGGLE_ID:
                            root.after(0, _toggle_mic)
            finally:
                user32.UnregisterHotKey(None, HOTKEY_COMMAND_BAR_ID)
                user32.UnregisterHotKey(None, HOTKEY_KILL_ALL_ID)
                user32.UnregisterHotKey(None, HOTKEY_MIC_TOGGLE_ID)

        threading.Thread(target=_hotkey_loop, daemon=True).start()
    else:
        _toggle()

    try:
        root.mainloop()
    finally:
        if tray_icon is not None:
            try:
                tray_icon.stop()
            except Exception:  # noqa: BLE001
                pass
    return 0

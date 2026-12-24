"""Win32 SendInput actuation with PER_MONITOR_AWARE_V2 DPI and <1 ms human interrupt hook.

Hard invariants:
  * Normalizes (0.0..1.0) coordinates to Win32 virtual-desktop 0..65535 absolute space.
  * Every input sequence runs inside ``try/finally`` guaranteeing release of any held
    mouse buttons and modifier keys (Ctrl, Shift, Alt, Win) on error or abort.
  * Low-level ``WH_MOUSE_LL`` + ``WH_KEYBOARD_LL`` hooks ignore synthetic injected events
    (``LLMHF_INJECTED`` / ``LLKHF_INJECTED``) and trip ``AbortEvent`` immediately when
    the physical user moves the mouse >6 px, presses any physical key, double-taps Esc
    within 1 s, or presses F12.
"""

from __future__ import annotations

import ctypes
import math
import os
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Optional, Sequence

IS_WINDOWS = os.name == "nt"

# ── Win32 constants ───────────────────────────────────────────────────────────
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
INPUT_HARDWARE = 2

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_SCANCODE = 0x0008

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_MOUSEMOVE = 0x0200
WM_QUIT = 0x0012

LLMHF_INJECTED = 0x00000001
LLMHF_LOWER_IL_INJECTED = 0x00000002
LLKHF_INJECTED = 0x00000010
LLKHF_LOWER_IL_INJECTED = 0x00000002

VK_BACK = 0x08
VK_TAB = 0x09
VK_RETURN = 0x0D
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_PAUSE = 0x13
VK_CAPITAL = 0x14
VK_ESCAPE = 0x1B
VK_SPACE = 0x20
VK_PRIOR = 0x21
VK_NEXT = 0x22
VK_END = 0x23
VK_HOME = 0x24
VK_LEFT = 0x25
VK_UP = 0x26
VK_RIGHT = 0x27
VK_DOWN = 0x28
VK_DELETE = 0x2E
VK_INSERT = 0x2D
VK_LWIN = 0x5B
VK_RWIN = 0x5C
VK_LSHIFT = 0xA0
VK_RSHIFT = 0xA1
VK_LCONTROL = 0xA2
VK_RCONTROL = 0xA3
VK_LMENU = 0xA4
VK_RMENU = 0xA5
VK_F1 = 0x70
VK_F12 = 0x7B

WHEEL_DELTA = 120

MODIFIER_VKS: tuple[int, ...] = (
    VK_LCONTROL,
    VK_RCONTROL,
    VK_CONTROL,
    VK_LSHIFT,
    VK_RSHIFT,
    VK_SHIFT,
    VK_LMENU,
    VK_RMENU,
    VK_MENU,
    VK_LWIN,
    VK_RWIN,
)

KEY_NAME_TO_VK: dict[str, int] = {
    "ctrl": VK_CONTROL,
    "control": VK_CONTROL,
    "lctrl": VK_LCONTROL,
    "rctrl": VK_RCONTROL,
    "shift": VK_SHIFT,
    "lshift": VK_LSHIFT,
    "rshift": VK_RSHIFT,
    "alt": VK_MENU,
    "menu": VK_MENU,
    "lalt": VK_LMENU,
    "ralt": VK_RMENU,
    "win": VK_LWIN,
    "super": VK_LWIN,
    "meta": VK_LWIN,
    "lwin": VK_LWIN,
    "rwin": VK_RWIN,
    "enter": VK_RETURN,
    "return": VK_RETURN,
    "tab": VK_TAB,
    "esc": VK_ESCAPE,
    "escape": VK_ESCAPE,
    "space": VK_SPACE,
    "backspace": VK_BACK,
    "bs": VK_BACK,
    "delete": VK_DELETE,
    "del": VK_DELETE,
    "insert": VK_INSERT,
    "ins": VK_INSERT,
    "home": VK_HOME,
    "end": VK_END,
    "pageup": VK_PRIOR,
    "pgup": VK_PRIOR,
    "pagedown": VK_NEXT,
    "pgdn": VK_NEXT,
    "up": VK_UP,
    "down": VK_DOWN,
    "left": VK_LEFT,
    "right": VK_RIGHT,
    "capslock": VK_CAPITAL,
    "pause": VK_PAUSE,
    "plus": 0xBB,
    "equal": 0xBB,
    "equals": 0xBB,
    "minus": 0xBD,
    "comma": 0xBC,
    "period": 0xBE,
    "slash": 0xBF,
    "backslash": 0xDC,
    "semicolon": 0xBA,
    "quote": 0xDE,
    "grave": 0xC0,
    "lbracket": 0xDB,
    "rbracket": 0xDD,
    "multiply": 0x6A,
    "add": 0x6B,
    "subtract": 0x6D,
    "decimal": 0x6E,
    "divide": 0x6F,
}
for _i in range(1, 25):
    KEY_NAME_TO_VK[f"f{_i}"] = VK_F1 + (_i - 1)
for _c in "abcdefghijklmnopqrstuvwxyz":
    KEY_NAME_TO_VK[_c] = ord(_c.upper())
for _d in "0123456789":
    KEY_NAME_TO_VK[_d] = ord(_d)

EXTENDED_VKS = frozenset(
    {
        VK_INSERT,
        VK_DELETE,
        VK_HOME,
        VK_END,
        VK_PRIOR,
        VK_NEXT,
        VK_LEFT,
        VK_UP,
        VK_RIGHT,
        VK_DOWN,
        VK_LWIN,
        VK_RWIN,
        VK_RCONTROL,
        VK_RMENU,
    }
)

_BUTTON_FLAGS: dict[str, tuple[int, int]] = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}

# ── ctypes structures (correct on x64 and x86 Windows) ────────────────────────
ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("_union",)
    _fields_ = [
        ("type", wintypes.DWORD),
        ("_union", _INPUT_UNION),
    ]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wintypes.POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


# ── Exceptions & helpers ──────────────────────────────────────────────────────
class ControlState(str, Enum):
    IDLE = "IDLE"
    RUNNING = "RUNNING"
    PAUSED_HUMAN_CONTROL = "PAUSED_HUMAN_CONTROL"
    PAUSED_INPUT_REQUIRED = "PAUSED_INPUT_REQUIRED"
    HARD_STOP = "HARD_STOP"


class AbortError(RuntimeError):
    """Raised immediately when the human interrupt hook or abort event fires."""

    def __init__(self, reason: str = "human_interrupt", elapsed_ms: float = 0.0) -> None:
        super().__init__(f"Actuation aborted: {reason}")
        self.reason = reason
        self.elapsed_ms = elapsed_ms


class PausedError(AbortError):
    """Raised when the human yields/pauses execution (resumable, not hard-stopped)."""


class InputDispatchError(RuntimeError):
    """Raised when Windows accepts fewer input events than were requested."""

    def __init__(self, requested: int, sent: int) -> None:
        super().__init__(f"SendInput accepted {sent} of {requested} requested events")
        self.requested = requested
        self.sent = sent

    def to_result(self) -> dict[str, int | str]:
        return {
            "error": "input_dispatch_incomplete",
            "detail": str(self),
            "requested": self.requested,
            "sent": self.sent,
        }


_dpi_lock = threading.Lock()
_dpi_applied = False


def ensure_dpi_awareness() -> bool:
    """Apply PER_MONITOR_AWARE_V2 (-4) DPI awareness once per process."""
    global _dpi_applied
    if not IS_WINDOWS:
        return False
    with _dpi_lock:
        if _dpi_applied:
            return True
        try:
            user32 = ctypes.windll.user32
            user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
            ok = bool(user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)))
            if ok:
                _dpi_applied = True
                return True
            context = get_dpi_awareness_context()
            if context in {-4, 4294967292, 18446744073709551612}:
                _dpi_applied = True
                return True
            return False
        except Exception:  # noqa: BLE001
            return False


def get_dpi_awareness_context() -> Optional[int]:
    """Return the current Win32 thread DPI awareness context handle, if available."""
    if not IS_WINDOWS:
        return None
    try:
        user32 = ctypes.windll.user32
        user32.GetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        result = user32.GetThreadDpiAwarenessContext()
        if hasattr(result, "value"):
            value = int(result.value or 0)
        else:
            value = int(result or 0)
        return value or None
    except Exception:  # noqa: BLE001
        return None


def check_uipi_target(
    hwnd: int,
    *,
    target_elevated: Optional[bool] = None,
    self_elevated: Optional[bool] = None,
) -> dict[str, Any]:
    """Detect Windows UIPI elevation mismatch BEFORE silently dropping SendInput/UIA calls."""
    if not hwnd:
        return {
            "blocked": True,
            "reason": "invalid_hwnd",
            "hwnd": 0,
            "message": "A valid target window handle is required before input can be sent.",
        }
    if target_elevated is None or self_elevated is None:
        if not IS_WINDOWS:
            return {"blocked": False, "reason": ""}
        from .background_driver import get_window_pid, is_current_process_elevated, is_process_elevated  # noqa: PLC0415

        t_elev = is_process_elevated(get_window_pid(int(hwnd))) if target_elevated is None else bool(target_elevated)
        s_elev = is_current_process_elevated() if self_elevated is None else bool(self_elevated)
    else:
        t_elev = bool(target_elevated)
        s_elev = bool(self_elevated)
    if t_elev and not s_elev:
        return {
            "blocked": True,
            "reason": "uipi_blocked",
            "hwnd": int(hwnd),
            "message": "Target window is running elevated (Admin); Windows UIPI blocks non-elevated SendInput/UIA. Use the elevated helper or focus manually.",
        }
    return {"blocked": False, "reason": "", "hwnd": int(hwnd)}


def get_virtual_screen_bounds() -> tuple[int, int, int, int]:
    """Return (left, top, width, height) of the full Windows virtual desktop."""
    if not IS_WINDOWS:
        return (0, 0, 1920, 1080)
    ensure_dpi_awareness()
    user32 = ctypes.windll.user32
    left = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
    top = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
    width = max(1, int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)))
    height = max(1, int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)))
    return (left, top, width, height)


def get_cursor_pos() -> tuple[int, int]:
    """Return current physical cursor position in screen pixels."""
    if not IS_WINDOWS:
        return (0, 0)
    pt = wintypes.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    return (int(pt.x), int(pt.y))


def clamp01(val: float) -> float:
    v = float(val)
    if math.isnan(v):
        return 0.0
    return 0.0 if v < 0.0 else (1.0 if v > 1.0 else v)


def norm_to_absolute(x_norm: float, y_norm: float) -> tuple[int, int]:
    """Map normalized (0.0..1.0) virtual-desktop coords to Win32 0..65535 absolute coords."""
    ax = int(round(clamp01(x_norm) * 65535.0))
    ay = int(round(clamp01(y_norm) * 65535.0))
    return (max(0, min(65535, ax)), max(0, min(65535, ay)))


def px_to_norm(x_px: float, y_px: float, bounds: Optional[tuple[int, int, int, int]] = None) -> tuple[float, float]:
    """Map virtual-desktop pixel coordinates to normalized (0.0..1.0) coordinates."""
    left, top, width, height = bounds or get_virtual_screen_bounds()
    denom_x = max(1.0, float(width - 1))
    denom_y = max(1.0, float(height - 1))
    return (clamp01((float(x_px) - left) / denom_x), clamp01((float(y_px) - top) / denom_y))


def norm_to_px(x_norm: float, y_norm: float, bounds: Optional[tuple[int, int, int, int]] = None) -> tuple[int, int]:
    """Map normalized (0.0..1.0) coordinates to virtual-desktop pixel coordinates."""
    left, top, width, height = bounds or get_virtual_screen_bounds()
    px = left + int(round(clamp01(x_norm) * max(0, width - 1)))
    py = top + int(round(clamp01(y_norm) * max(0, height - 1)))
    return (px, py)


def resolve_vk(key: str | int) -> int:
    """Resolve a human key name (e.g., 'ctrl', 'enter', 'a', 'f12') to a Win32 VK code."""
    if isinstance(key, int):
        return key
    raw = str(key or "").strip().lower()
    if raw in KEY_NAME_TO_VK:
        return KEY_NAME_TO_VK[raw]
    if len(raw) == 1:
        if IS_WINDOWS:
            vk = ctypes.windll.user32.VkKeyScanW(ord(raw)) & 0xFF
            if vk and vk != 0xFF:
                return int(vk)
        return ord(raw.upper())
    raise ValueError(f"Unknown key name: {key!r}")


_CALCULATOR_ASCII_CHARS = frozenset("0123456789+-*/")


def _map_vk_to_scan(vk: int) -> int:
    if not IS_WINDOWS:
        return 0
    mapper = ctypes.windll.user32.MapVirtualKeyW
    mapper.argtypes = [wintypes.UINT, wintypes.UINT]
    mapper.restype = wintypes.UINT
    scan = int(mapper(int(vk), 0))
    if not scan:
        raise OSError(f"MapVirtualKeyW returned no scan code for VK 0x{int(vk):02X}")
    return scan


def _calculator_char_key(char: str) -> Optional[tuple[int, int, bool]]:
    if not IS_WINDOWS or char not in _CALCULATOR_ASCII_CHARS:
        return None
    mapper = ctypes.windll.user32.VkKeyScanW
    mapper.argtypes = [wintypes.WCHAR]
    mapper.restype = ctypes.c_short
    packed = int(mapper(char))
    if packed == -1:
        raise ValueError(f"No virtual-key mapping for Calculator character {char!r}")
    vk = packed & 0xFF
    modifiers = (packed >> 8) & 0xFF
    if modifiers & ~1:
        raise ValueError(f"Unsupported keyboard modifiers for Calculator character {char!r}")
    return vk, _map_vk_to_scan(vk), bool(modifiers & 1)


def _make_mouse_input(dx: int = 0, dy: int = 0, mouse_data: int = 0, flags: int = 0) -> INPUT:
    inp = INPUT(type=INPUT_MOUSE)
    inp.mi = MOUSEINPUT(
        dx=int(dx),
        dy=int(dy),
        mouseData=int(mouse_data) & 0xFFFFFFFF,
        dwFlags=int(flags),
        time=0,
        dwExtraInfo=0,
    )
    return inp


def _make_key_input(vk: int = 0, scan: int = 0, flags: int = 0) -> INPUT:
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.ki = KEYBDINPUT(
        wVk=int(vk) & 0xFFFF,
        wScan=int(scan) & 0xFFFF,
        dwFlags=int(flags),
        time=0,
        dwExtraInfo=0,
    )
    return inp


def _send_inputs_win32(inputs: Sequence[INPUT]) -> int:
    if not inputs:
        return 0
    if not IS_WINDOWS:
        return len(inputs)
    arr_type = INPUT * len(inputs)
    arr = arr_type(*inputs)
    return int(ctypes.windll.user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT)))


# ── Low-level human interrupt hook (<1 ms abort signal) ───────────────────────
@dataclass
class AbortRecord:
    reason: str
    event_ns: int
    abort_ns: int
    detail: str = ""

    @property
    def detect_latency_ms(self) -> float:
        return max(0.0, (self.abort_ns - self.event_ns) / 1_000_000.0)


class HumanInterruptHook:
    """Win32 WH_MOUSE_LL + WH_KEYBOARD_LL physical-input interrupt detector.

    Ignores injected/synthetic events (LLMHF_INJECTED / LLKHF_INJECTED) so the
    agent's own SendInput actions never self-abort. Immediately trips ``abort_event``
    when the physical user:
      * moves the mouse > ``move_threshold_px`` (default 6 px),
      * presses any physical key,
      * double-taps Esc within ``esc_double_tap_s`` (default 1.0 s), or
      * presses F12.
    """

    def __init__(
        self,
        *,
        move_threshold_px: float = 6.0,
        esc_double_tap_s: float = 1.0,
        abort_on_any_key: bool = True,
        on_abort: Optional[Callable[[AbortRecord], None]] = None,
        bar_input_focused_fn: Optional[Callable[[], bool]] = None,
        pause_on_yield: bool = True,
    ) -> None:
        self.move_threshold_px = float(move_threshold_px)
        self.esc_double_tap_s = float(esc_double_tap_s)
        self.abort_on_any_key = bool(abort_on_any_key)
        self.on_abort = on_abort
        self.bar_input_focused_fn = bar_input_focused_fn
        self.pause_on_yield = bool(pause_on_yield)

        self.abort_event = threading.Event()
        self.pause_event = threading.Event()
        self.hard_stop_event = threading.Event()
        self.control_state: ControlState = ControlState.IDLE
        self._state_lock = threading.Lock()
        self._baseline_pt: Optional[tuple[int, int]] = None
        self._last_esc_ns: int = 0
        self._last_abort: Optional[AbortRecord] = None
        self._active = False
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._thread_id: int = 0
        self._ready = threading.Event()
        self._hook_error: Optional[str] = None
        # Keep ctypes callback references alive for the entire lifetime of the hooks.
        self._mouse_proc_ref: Any = None
        self._kbd_proc_ref: Any = None

    def _is_bar_input_focused(self) -> bool:
        fn = self.bar_input_focused_fn
        if fn is None:
            return False
        try:
            return bool(fn())
        except Exception:  # noqa: BLE001
            return False

    @property
    def is_paused(self) -> bool:
        return self.control_state is ControlState.PAUSED_HUMAN_CONTROL

    @property
    def is_hard_stopped(self) -> bool:
        return self.control_state is ControlState.HARD_STOP

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def hook_error(self) -> Optional[str]:
        return self._hook_error

    @property
    def last_abort(self) -> Optional[AbortRecord]:
        return self._last_abort

    def arm_baseline(self, pt: Optional[tuple[int, int]] = None) -> None:
        """Reset pause/stop state and anchor the physical mouse baseline to current cursor."""
        self.abort_event.clear()
        self.pause_event.clear()
        self.hard_stop_event.clear()
        with self._state_lock:
            self._last_abort = None
            self._last_esc_ns = 0
            self._baseline_pt = pt if pt is not None else get_cursor_pos()
            self._active = True
            self.control_state = ControlState.RUNNING

    def resume(self, pt: Optional[tuple[int, int]] = None) -> bool:
        """Resume from PAUSED_HUMAN_CONTROL. Returns False if HARD_STOP or not paused."""
        with self._state_lock:
            if self.hard_stop_event.is_set() or self.control_state is ControlState.HARD_STOP:
                return False
            self.pause_event.clear()
            self.abort_event.clear()
            self._last_abort = None
            self._baseline_pt = pt if pt is not None else get_cursor_pos()
            self._active = True
            self.control_state = ControlState.RUNNING
            return True

    def pause_human(self, reason: str = "human_yield", detail: str = "") -> None:
        self._trip(reason, time.perf_counter_ns(), detail=detail, hard=False)

    def hard_stop(self, reason: str = "stop_button", detail: str = "") -> None:
        self._trip(reason, time.perf_counter_ns(), detail=detail, hard=True)

    def disarm(self) -> None:
        """Stop tripping aborts when the agent is idle (hooks remain installed if started)."""
        with self._state_lock:
            self._active = False
            if self.control_state is ControlState.RUNNING:
                self.control_state = ControlState.IDLE

    def reset(self) -> None:
        self.abort_event.clear()
        self.pause_event.clear()
        self.hard_stop_event.clear()
        with self._state_lock:
            self._last_abort = None
            self._baseline_pt = get_cursor_pos()
            self.control_state = ControlState.IDLE

    def _trip(self, reason: str, event_ns: int, detail: str = "", *, hard: bool = False) -> None:
        abort_ns = time.perf_counter_ns()
        rec = AbortRecord(reason=reason, event_ns=event_ns, abort_ns=abort_ns, detail=detail)
        should_notify = False
        with self._state_lock:
            if hard:
                if not self.hard_stop_event.is_set():
                    self._last_abort = rec
                    self.control_state = ControlState.HARD_STOP
                    self.pause_event.clear()
                    self.hard_stop_event.set()
                    self.abort_event.set()
                    should_notify = True
            else:
                if not self.abort_event.is_set():
                    self._last_abort = rec
                    self.control_state = ControlState.PAUSED_HUMAN_CONTROL if self.pause_on_yield else ControlState.HARD_STOP
                    if self.pause_on_yield:
                        self.pause_event.set()
                    else:
                        self.hard_stop_event.set()
                    self.abort_event.set()
                    should_notify = True
        if should_notify and self.on_abort is not None:
            try:
                self.on_abort(rec)
            except Exception:  # noqa: BLE001
                pass

    def _handle_mouse_event(self, x: int, y: int, flags: int, event_ns: Optional[int] = None) -> bool:
        """Process one low-level mouse move event. Returns True if pause/abort fired."""
        if flags & (LLMHF_INJECTED | LLMHF_LOWER_IL_INJECTED):
            return False
        if not self._active:
            return False
        ns = event_ns if event_ns is not None else time.perf_counter_ns()
        bx, by = self._baseline_pt if self._baseline_pt is not None else (x, y)
        if self._baseline_pt is None:
            self._baseline_pt = (x, y)
            return False
        dist = math.hypot(float(x - bx), float(y - by))
        if dist > self.move_threshold_px:
            # Physical mouse nudge -> PAUSED_HUMAN_CONTROL (resumable!)
            self._trip("mouse_move", ns, f"moved {dist:.1f}px ({bx},{by})->({x},{y})", hard=False)
            return True
        return False

    def _handle_keyboard_event(self, vk: int, flags: int, msg: int, event_ns: Optional[int] = None) -> bool:
        """Process one low-level keyboard event. Returns True if pause/hard-stop fired."""
        if flags & (LLKHF_INJECTED | LLKHF_LOWER_IL_INJECTED):
            return False
        if msg not in (WM_KEYDOWN, WM_SYSKEYDOWN):
            return False
        ns = event_ns if event_ns is not None else time.perf_counter_ns()
        if vk == VK_F12:
            self._trip("f12", ns, "F12 emergency hard stop", hard=True)
            return True
        in_bar_input = self._is_bar_input_focused()
        if vk == VK_ESCAPE:
            # Draft protection: ignore Escx2 hard-stop while cursor is inside the floating bar input!
            if in_bar_input:
                return False
            prev = self._last_esc_ns
            self._last_esc_ns = ns
            if prev and (ns - prev) <= int(self.esc_double_tap_s * 1_000_000_000):
                self._trip("esc_double_tap", ns, "Esc double-tap within 1 s", hard=True)
                return True
            if self._active and self.abort_on_any_key:
                self._trip("key_press", ns, "vk=0x1B (Esc)", hard=False)
                return True
            return False
        # Typing inside the floating bar input is steering/drafting, never a human interrupt.
        if in_bar_input:
            return False
        if self._active and self.abort_on_any_key:
            self._trip("key_press", ns, f"vk=0x{vk:02X}", hard=False)
            return True
        return False

    def simulate_physical_event(
        self,
        *,
        kind: str,
        x: int = 0,
        y: int = 0,
        vk: int = 0,
        flags: int = 0,
        msg: int = WM_KEYDOWN,
    ) -> bool:
        """Deterministic hook event injection helper for unit tests."""
        if kind == "mouse":
            return self._handle_mouse_event(x, y, flags)
        if kind == "key":
            return self._handle_keyboard_event(vk, flags, msg)
        raise ValueError(f"Unknown simulated event kind: {kind!r}")

    def start(self, *, timeout_s: float = 2.0) -> bool:
        """Install WH_MOUSE_LL and WH_KEYBOARD_LL on a dedicated Win32 message-pump thread."""
        if not IS_WINDOWS:
            self._hook_error = "non-windows platform"
            return False
        if self._running:
            return True
        self._ready.clear()
        self._hook_error = None
        self._thread = threading.Thread(target=self._hook_loop, name="jarvis-ll-interrupt", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=timeout_s)
        return self._running

    def stop(self) -> None:
        if not self._running:
            return
        self._running = False
        self._active = False
        if IS_WINDOWS and self._thread_id:
            try:
                ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            except Exception:  # noqa: BLE001
                pass
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None

    def _hook_loop(self) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        LRESULT = ctypes.c_ssize_t
        HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = wintypes.HHOOK
        user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.CallNextHookEx.restype = LRESULT
        user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
        user32.UnhookWindowsHookEx.restype = wintypes.BOOL
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE

        def _mouse_proc(nCode: int, wParam: int, lParam: int) -> int:
            if nCode >= 0 and wParam == WM_MOUSEMOVE and lParam:
                info = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                self._handle_mouse_event(int(info.pt.x), int(info.pt.y), int(info.flags))
            return int(user32.CallNextHookEx(None, nCode, wParam, lParam))

        def _kbd_proc(nCode: int, wParam: int, lParam: int) -> int:
            if nCode >= 0 and lParam:
                info = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                self._handle_keyboard_event(int(info.vkCode), int(info.flags), int(wParam))
            return int(user32.CallNextHookEx(None, nCode, wParam, lParam))

        self._mouse_proc_ref = HOOKPROC(_mouse_proc)
        self._kbd_proc_ref = HOOKPROC(_kbd_proc)
        self._thread_id = int(kernel32.GetCurrentThreadId())
        hmod = kernel32.GetModuleHandleW(None)

        h_mouse = user32.SetWindowsHookExW(WH_MOUSE_LL, self._mouse_proc_ref, hmod, 0)
        h_kbd = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._kbd_proc_ref, hmod, 0)
        if not h_mouse or not h_kbd:
            if h_mouse:
                user32.UnhookWindowsHookEx(h_mouse)
            if h_kbd:
                user32.UnhookWindowsHookEx(h_kbd)
            self._hook_error = f"SetWindowsHookExW failed (mouse={bool(h_mouse)}, kbd={bool(h_kbd)})"
            self._ready.set()
            return

        self._running = True
        self._ready.set()
        msg = wintypes.MSG()
        try:
            while self._running:
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            user32.UnhookWindowsHookEx(h_mouse)
            user32.UnhookWindowsHookEx(h_kbd)
            self._running = False


# ── Safe SendInput Actuator ───────────────────────────────────────────────────
class Win32Actuator:
    """Normalized SendInput desktop actuator with guaranteed button/modifier release."""

    def __init__(
        self,
        *,
        interrupt_hook: Optional[HumanInterruptHook] = None,
        abort_event: Optional[threading.Event] = None,
        send_input_fn: Optional[Callable[[Sequence[INPUT]], int]] = None,
        cursor_pos_fn: Optional[Callable[[], tuple[int, int]]] = None,
        bounds_fn: Optional[Callable[[], tuple[int, int, int, int]]] = None,
        glide_default_ms: int = 55,
    ) -> None:
        ensure_dpi_awareness()
        self.interrupt_hook = interrupt_hook
        self.abort_event = abort_event if abort_event is not None else (
            interrupt_hook.abort_event if interrupt_hook is not None else threading.Event()
        )
        self._send_input = send_input_fn or _send_inputs_win32
        self._get_cursor = cursor_pos_fn or get_cursor_pos
        self._get_bounds = bounds_fn or get_virtual_screen_bounds
        self.glide_default_ms = max(0, min(500, int(glide_default_ms)))

        self._lock = threading.RLock()
        self._held_buttons: set[str] = set()
        self._held_modifiers: list[int] = []
        self._last_release_ms: float = 0.0

        if self.interrupt_hook is not None and self.interrupt_hook.on_abort is None:
            self.interrupt_hook.on_abort = self._on_hook_abort

    @property
    def last_release_ms(self) -> float:
        return self._last_release_ms

    def _on_hook_abort(self, _rec: AbortRecord) -> None:
        # Release any held buttons/keys immediately on the abort thread (<1 ms).
        self.release_all()

    def _check_abort(self) -> None:
        if self.abort_event.is_set():
            reason = "abort_event"
            elapsed_ms = 0.0
            if self.interrupt_hook is not None and self.interrupt_hook.last_abort is not None:
                reason = self.interrupt_hook.last_abort.reason
                elapsed_ms = (time.perf_counter_ns() - self.interrupt_hook.last_abort.event_ns) / 1_000_000.0
            if self.interrupt_hook is not None and self.interrupt_hook.is_paused:
                raise PausedError(reason=reason, elapsed_ms=elapsed_ms)
            raise AbortError(reason=reason, elapsed_ms=elapsed_ms)

    def _send(self, inputs: Sequence[INPUT]) -> int:
        sent = int(self._send_input(inputs))
        if sent != len(inputs):
            raise InputDispatchError(len(inputs), sent)
        return sent

    def _send_unicode_batch(self, inputs: list[INPUT], units: list[int]) -> None:
        try:
            self._send(inputs)
        except InputDispatchError as exc:
            if 0 <= exc.sent < len(inputs) and exc.sent % 2:
                unit = units[exc.sent // 2]
                self._send(
                    [
                        _make_key_input(
                            vk=0,
                            scan=unit,
                            flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP,
                        )
                    ]
                )
            raise

    def _send_calculator_character(self, char: str, *, char_delay_ms: float) -> bool:
        mapping = _calculator_char_key(char)
        if mapping is None:
            return False
        vk, scan, needs_shift = mapping
        shift_scan = _map_vk_to_scan(VK_LSHIFT) if needs_shift else 0
        try:
            with self._lock:
                if needs_shift:
                    self._held_modifiers.append(VK_LSHIFT)
                    self._send([_make_key_input(vk=VK_LSHIFT, scan=shift_scan)])
                self._held_modifiers.append(vk)
                self._send(
                    [
                        _make_key_input(vk=vk, scan=scan),
                        _make_key_input(vk=vk, scan=scan, flags=KEYEVENTF_KEYUP),
                    ]
                )
                self._held_modifiers.remove(vk)
                if needs_shift:
                    self._send(
                        [_make_key_input(vk=VK_LSHIFT, scan=shift_scan, flags=KEYEVENTF_KEYUP)]
                    )
                    self._held_modifiers.remove(VK_LSHIFT)
            if char_delay_ms > 0:
                time.sleep(float(char_delay_ms) / 1000.0)
            return True
        finally:
            self.release_all(force_all_modifiers=False)

    def release_all(self, *, force_all_modifiers: bool = True) -> float:
        """Guarantee release of any held mouse buttons and modifier keys. Returns ms elapsed."""
        t0 = time.perf_counter()
        events: list[INPUT] = []
        with self._lock:
            for btn in list(self._held_buttons):
                _, up_flag = _BUTTON_FLAGS.get(btn, _BUTTON_FLAGS["left"])
                events.append(_make_mouse_input(flags=up_flag))
            self._held_buttons.clear()

            if force_all_modifiers:
                seen: set[int] = set()
                for vk in list(reversed(self._held_modifiers)) + list(MODIFIER_VKS):
                    if vk in seen:
                        continue
                    seen.add(vk)
                    flags = KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0)
                    events.append(_make_key_input(vk=vk, flags=flags))
            else:
                for vk in reversed(self._held_modifiers):
                    flags = KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0)
                    events.append(_make_key_input(vk=vk, flags=flags))
            self._held_modifiers.clear()

            if events:
                self._send(events)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        self._last_release_ms = dt_ms
        return dt_ms

    def _arm_if_hooked(self) -> None:
        if self.interrupt_hook is not None and not self.abort_event.is_set():
            self.interrupt_hook.arm_baseline(self._get_cursor())

    def move(self, x_norm: float, y_norm: float, *, duration_ms: Optional[int] = None) -> dict[str, Any]:
        """Smooth ease-out cursor glide (default 55 ms, clamped 0..500 ms) in normalized coords."""
        t0 = time.perf_counter()
        self._check_abort()
        dur = self.glide_default_ms if duration_ms is None else max(0, min(500, int(duration_ms)))
        bounds = self._get_bounds()
        tx, ty = norm_to_absolute(x_norm, y_norm)
        try:
            if dur <= 0:
                self._send([_make_mouse_input(dx=tx, dy=ty, flags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK)])
            else:
                cx_px, cy_px = self._get_cursor()
                sx_norm, sy_norm = px_to_norm(cx_px, cy_px, bounds)
                ex_norm, ey_norm = clamp01(x_norm), clamp01(y_norm)
                steps = max(4, min(16, dur // 6))
                step_sleep = (dur / 1000.0) / steps
                for i in range(1, steps + 1):
                    self._check_abort()
                    u = i / steps
                    # Cubic ease-out for natural human-like glide
                    eased = 1.0 - (1.0 - u) ** 3
                    ix = sx_norm + (ex_norm - sx_norm) * eased
                    iy = sy_norm + (ey_norm - sy_norm) * eased
                    ax, ay = norm_to_absolute(ix, iy)
                    self._send([_make_mouse_input(dx=ax, dy=ay, flags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK)])
                    if i < steps:
                        time.sleep(step_sleep)
            return {"ok": True, "x": clamp01(x_norm), "y": clamp01(y_norm), "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2)}
        finally:
            self.release_all(force_all_modifiers=False)

    def click(
        self,
        x_norm: float,
        y_norm: float,
        *,
        button: str = "left",
        double: bool = False,
        glide_ms: Optional[int] = None,
    ) -> dict[str, Any]:
        """Move smoothly to normalized (x, y) and click/double-click/right-click."""
        t0 = time.perf_counter()
        btn = str(button or "left").lower()
        if btn not in _BUTTON_FLAGS:
            raise ValueError(f"Unsupported mouse button: {button!r}")
        down_flag, up_flag = _BUTTON_FLAGS[btn]
        try:
            self._check_abort()
            self.move(x_norm, y_norm, duration_ms=glide_ms)
            self._check_abort()
            clicks = 2 if double else 1
            for c in range(clicks):
                self._check_abort()
                with self._lock:
                    self._held_buttons.add(btn)
                    self._send([_make_mouse_input(flags=down_flag)])
                time.sleep(0.012)
                with self._lock:
                    self._send([_make_mouse_input(flags=up_flag)])
                    self._held_buttons.discard(btn)
                if c + 1 < clicks:
                    time.sleep(0.035)
            return {
                "ok": True,
                "button": btn,
                "double": double,
                "x": clamp01(x_norm),
                "y": clamp01(y_norm),
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        finally:
            self.release_all()

    def drag(
        self,
        x1_norm: float,
        y1_norm: float,
        x2_norm: float,
        y2_norm: float,
        *,
        button: str = "left",
        duration_ms: int = 160,
    ) -> dict[str, Any]:
        """Smoothly drag from (x1, y1) to (x2, y2) in normalized coords."""
        t0 = time.perf_counter()
        btn = str(button or "left").lower()
        if btn not in _BUTTON_FLAGS:
            raise ValueError(f"Unsupported mouse button: {button!r}")
        down_flag, up_flag = _BUTTON_FLAGS[btn]
        try:
            self._check_abort()
            self.move(x1_norm, y1_norm, duration_ms=self.glide_default_ms)
            self._check_abort()
            with self._lock:
                self._held_buttons.add(btn)
                self._send([_make_mouse_input(flags=down_flag)])
            time.sleep(0.02)
            self.move(x2_norm, y2_norm, duration_ms=max(40, min(500, int(duration_ms))))
            self._check_abort()
            time.sleep(0.015)
            with self._lock:
                self._send([_make_mouse_input(flags=up_flag)])
                self._held_buttons.discard(btn)
            return {
                "ok": True,
                "from": [clamp01(x1_norm), clamp01(y1_norm)],
                "to": [clamp01(x2_norm), clamp01(y2_norm)],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        finally:
            self.release_all()

    def scroll(
        self,
        *,
        delta_y: int = 0,
        delta_x: int = 0,
        x_norm: Optional[float] = None,
        y_norm: Optional[float] = None,
    ) -> dict[str, Any]:
        """Scroll vertical (delta_y notches) and/or horizontal (delta_x notches)."""
        t0 = time.perf_counter()
        try:
            self._check_abort()
            if x_norm is not None and y_norm is not None:
                self.move(x_norm, y_norm, duration_ms=40)
            events: list[INPUT] = []
            if delta_y:
                events.append(_make_mouse_input(mouse_data=int(delta_y) * WHEEL_DELTA, flags=MOUSEEVENTF_WHEEL))
            if delta_x:
                events.append(_make_mouse_input(mouse_data=int(delta_x) * WHEEL_DELTA, flags=MOUSEEVENTF_HWHEEL))
            if events:
                self._send(events)
            return {"ok": True, "delta_y": int(delta_y), "delta_x": int(delta_x), "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2)}
        finally:
            self.release_all(force_all_modifiers=False)

    def type_text(self, text: str, *, char_delay_ms: float = 0.0) -> dict[str, Any]:
        """Type Calculator ASCII keys with VK/scan-code pairs; use Unicode for other text."""
        t0 = time.perf_counter()
        payload = str(text or "")
        if not payload:
            return {"ok": True, "chars": 0, "latency_ms": 0.0}
        try:
            self._check_abort()
            unicode_units: list[int] = []

            def flush_unicode() -> None:
                if not unicode_units:
                    return
                if char_delay_ms <= 0:
                    for idx in range(0, len(unicode_units), 16):
                        self._check_abort()
                        chunk_units = unicode_units[idx : idx + 16]
                        batch: list[INPUT] = []
                        for unit in chunk_units:
                            batch.append(_make_key_input(vk=0, scan=unit, flags=KEYEVENTF_UNICODE))
                            batch.append(_make_key_input(vk=0, scan=unit, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
                        self._send_unicode_batch(batch, chunk_units)
                else:
                    delay_s = float(char_delay_ms) / 1000.0
                    for unit in unicode_units:
                        self._check_abort()
                        self._send_unicode_batch(
                            [
                                _make_key_input(vk=0, scan=unit, flags=KEYEVENTF_UNICODE),
                                _make_key_input(vk=0, scan=unit, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP),
                            ],
                            [unit],
                        )
                        time.sleep(delay_s)
                unicode_units.clear()

            for char in payload:
                self._check_abort()
                if char in _CALCULATOR_ASCII_CHARS and IS_WINDOWS:
                    flush_unicode()
                    self._send_calculator_character(char, char_delay_ms=char_delay_ms)
                    continue
                raw_u16 = char.encode("utf-16-le")
                char_units = [
                    int.from_bytes(raw_u16[i : i + 2], "little")
                    for i in range(0, len(raw_u16), 2)
                ]
                if char_delay_ms > 0:
                    flush_unicode()
                    for unit in char_units:
                        self._check_abort()
                        self._send_unicode_batch(
                            [
                                _make_key_input(vk=0, scan=unit, flags=KEYEVENTF_UNICODE),
                                _make_key_input(vk=0, scan=unit, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP),
                            ],
                            [unit],
                        )
                        time.sleep(float(char_delay_ms) / 1000.0)
                else:
                    unicode_units.extend(char_units)
                    if len(unicode_units) >= 16:
                        flush_unicode()
            flush_unicode()
            return {"ok": True, "chars": len(payload), "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2)}
        finally:
            self.release_all(force_all_modifiers=False)

    def press(self, key: str | int) -> dict[str, Any]:
        """Press and release a single key."""
        t0 = time.perf_counter()
        vk = resolve_vk(key)
        ext = KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0
        scan = _map_vk_to_scan(vk)
        try:
            self._check_abort()
            with self._lock:
                self._held_modifiers.append(vk)
                self._send([_make_key_input(vk=vk, scan=scan, flags=ext)])
            time.sleep(0.01)
            with self._lock:
                self._send([_make_key_input(vk=vk, scan=scan, flags=ext | KEYEVENTF_KEYUP)])
                if vk in self._held_modifiers:
                    self._held_modifiers.remove(vk)
            return {"ok": True, "key": str(key), "vk": vk, "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2)}
        finally:
            self.release_all()

    def hotkey(self, keys: Sequence[str | int]) -> dict[str, Any]:
        """Send an atomic hotkey chord (e.g. ['ctrl', 'c']) with guaranteed modifier release."""
        t0 = time.perf_counter()
        vks = [resolve_vk(k) for k in keys if str(k).strip()]
        if not vks:
            return {"ok": False, "error": "empty hotkey"}
        try:
            self._check_abort()
            events: list[INPUT] = []
            with self._lock:
                for vk in vks:
                    ext = KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0
                    self._held_modifiers.append(vk)
                    events.append(_make_key_input(vk=vk, flags=ext))
                for vk in reversed(vks):
                    ext = KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0
                    events.append(_make_key_input(vk=vk, flags=ext | KEYEVENTF_KEYUP))
                self._send(events)
                self._held_modifiers.clear()
            return {"ok": True, "keys": [str(k) for k in keys], "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2)}
        finally:
            self.release_all()

    def paste(self, text: str) -> dict[str, Any]:
        """Copy text to Windows clipboard and emit atomic Ctrl+V."""
        t0 = time.perf_counter()
        if not IS_WINDOWS:
            return {"ok": False, "error": "clipboard paste requires Windows"}
        import win32clipboard  # noqa: PLC0415
        import win32con  # noqa: PLC0415

        self._check_abort()
        for _ in range(5):
            try:
                win32clipboard.OpenClipboard()
                try:
                    win32clipboard.EmptyClipboard()
                    win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, str(text or ""))
                finally:
                    win32clipboard.CloseClipboard()
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.015)
        res = self.hotkey(["ctrl", "v"])
        res["chars"] = len(str(text or ""))
        res["latency_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        return res

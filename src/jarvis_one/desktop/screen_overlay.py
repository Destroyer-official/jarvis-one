"""Lightweight topmost Win32 overlay supporting Execution & Teach/Guide modes.

Modes:
  * **Click-Through Execution Mode** (`mode="execution"`): neon target boxes, arrows,
    and compact status pill (`[Active Step | Esc×2 or Move Mouse to Pause]`, or
    `[Paused — click Resume or Stop]`). Entire window stays `WS_EX_TRANSPARENT`.
  * **Interactive Annotation / Teach Mode** (`mode="teach"`): draws circles, arrows,
    and styled floating explanation cards without moving the mouse or clicking.
    Each annotation carries a tiny `18×18 px` top-left `X` dismiss button; `WM_NCHITTEST`
    hit-tests ONLY those `18×18 px` `X` corners while keeping the rest of the screen
    fully click-through (`HTTRANSPARENT = -1`).

Supports dynamic color themes (e.g. "green on dark background") via `parse_overlay_style`.
"""

from __future__ import annotations

import math
import os
import re
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from typing import Any, Optional

from .win32_actuation import ensure_dpi_awareness, get_virtual_screen_bounds, norm_to_px

IS_WINDOWS = os.name == "nt"

# Win32 constants
WS_POPUP = 0x80000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000

SW_SHOWNOACTIVATE = 4
SW_HIDE = 0
LWA_COLORKEY = 0x00000001
LWA_ALPHA = 0x00000002
WM_PAINT = 0x000F
WM_DESTROY = 0x0002
WM_ERASEBKGND = 0x0014
WM_NCHITTEST = 0x0084
WM_LBUTTONDOWN = 0x0201
HTTRANSPARENT = -1
HTCLIENT = 1
WM_APP = 0x8000
WM_OVERLAY_UPDATE = WM_APP + 1
WM_OVERLAY_STOP = WM_APP + 2
WM_OVERLAY_HIDE = WM_APP + 3
WM_OVERLAY_SET_STYLE = WM_APP + 4

GWL_EXSTYLE = -20
DISMISS_SIZE_PX = 18

COLOR_KEY_RGB = (255, 0, 255)  # Magenta chroma key (fully transparent)

NAMED_COLORS: dict[str, tuple[int, int, int]] = {
    "green": (52, 211, 153),
    "lime": (132, 204, 22),
    "cyan": (34, 211, 238),
    "teal": (0, 230, 180),
    "blue": (96, 165, 250),
    "red": (248, 113, 113),
    "amber": (251, 191, 36),
    "yellow": (250, 204, 21),
    "orange": (251, 146, 60),
    "purple": (192, 132, 252),
    "pink": (244, 114, 182),
    "white": (248, 250, 252),
    "light": (241, 245, 249),
    "gray": (148, 163, 184),
    "dark": (12, 20, 36),
    "black": (8, 12, 20),
    "navy": (15, 23, 42),
}


def _rgb(r: int, g: int, b: int) -> int:
    return (int(r) & 0xFF) | ((int(g) & 0xFF) << 8) | ((int(b) & 0xFF) << 16)


def _set_ex_transparent(ex_style: int, enabled: bool) -> int:
    return ex_style | WS_EX_TRANSPARENT if enabled else ex_style & ~WS_EX_TRANSPARENT


def _wants_ex_transparent(mode: str, boxes: list[OverlayBox]) -> bool:
    return not (mode == "teach" and any(box.dismissible for box in boxes))


def _iter_unique_rects(
    rects: list[tuple[int, int, int, int]],
) -> Iterator[tuple[int, int, int, int]]:
    seen: set[tuple[int, int, int, int]] = set()
    for rect in rects:
        if rect not in seen:
            seen.add(rect)
            yield rect


def parse_overlay_style(spec: str) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    """Parse natural style text like 'green on dark background' into (fg_rgb, bg_rgb)."""
    low = str(spec or "").lower()
    fg = (0, 230, 180)
    bg = (12, 20, 36)
    m = re.search(r"([a-z]+)\s+(?:text\s+)?on\s+(?:a\s+)?([a-z]+)", low)
    if m:
        c_fg, c_bg = m.group(1), m.group(2)
        if c_fg in NAMED_COLORS:
            fg = NAMED_COLORS[c_fg]
        if c_bg in NAMED_COLORS:
            bg = NAMED_COLORS[c_bg]
        return fg, bg
    found = [NAMED_COLORS[w] for w in re.findall(r"[a-z]+", low) if w in NAMED_COLORS]
    if found:
        fg = found[0]
        if len(found) >= 2:
            bg = found[1]
    return fg, bg


@dataclass
class OverlayBox:
    x_norm: float
    y_norm: float
    w_norm: float
    h_norm: float
    label: str = ""
    color: tuple[int, int, int] = (0, 230, 180)
    bg_color: tuple[int, int, int] = (12, 20, 36)
    arrow_from: Optional[tuple[float, float]] = None
    expires_at: float = 0.0
    kind: str = "box"  # box | circle | arrow | note
    note_text: str = ""
    ann_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    dismissible: bool = True
    dismiss_rect_px: Optional[tuple[int, int, int, int]] = None  # screen-relative client coords


COMPANION_STATES: dict[str, tuple[tuple[int, int, int], str]] = {
    "idle": ((148, 163, 184), "circle"),
    "listening": ((56, 189, 248), "ring"),
    "thinking": ((192, 132, 252), "diamond"),
    "working": ((0, 230, 180), "arrow"),
    "paused": ((251, 191, 36), "bars"),
    "dry_run": ((251, 146, 60), "dashed"),
    "guide": ((52, 211, 153), "star"),
    "done": ((34, 197, 94), "check"),
}


def _companion_draw_commands(
    shape: str, x: int, y: int, radius: int
) -> list[tuple[str, tuple[Any, ...]]]:
    """Return Win32 drawing primitives for each companion marker shape."""
    r = max(1, int(radius))
    if shape == "ring":
        return [("ellipse_outline", (x - r, y - r, x + r, y + r))]
    if shape == "diamond":
        return [("polygon", ((x, y - r), (x + r, y), (x, y + r), (x - r, y)))]
    if shape == "arrow":
        return [
            (
                "polygon",
                (
                    (x, y - r),
                    (x + r, y),
                    (x + r // 2, y),
                    (x + r // 2, y + r),
                    (x - r // 2, y + r),
                    (x - r // 2, y),
                    (x - r, y),
                ),
            )
        ]
    if shape == "bars":
        return [
            ("rectangle", (x - 6, y - 7, x - 2, y + 7)),
            ("rectangle", (x + 2, y - 7, x + 6, y + 7)),
        ]
    if shape == "dashed":
        angles = (
            0,
            math.pi / 4,
            math.pi / 2,
            3 * math.pi / 4,
            math.pi,
            5 * math.pi / 4,
            3 * math.pi / 2,
            7 * math.pi / 4,
        )
        return [
            (
                "line",
                (
                    (int(x + r * math.cos(angle)), int(y + r * math.sin(angle))),
                    (int(x + (r - 3) * math.cos(angle)), int(y + (r - 3) * math.sin(angle))),
                ),
            )
            for angle in angles
        ]
    if shape == "star":
        points = tuple(
            (
                int(x + (r if i % 2 == 0 else r * 0.45) * math.cos(-math.pi / 2 + i * math.pi / 5)),
                int(y + (r if i % 2 == 0 else r * 0.45) * math.sin(-math.pi / 2 + i * math.pi / 5)),
            )
            for i in range(10)
        )
        return [("polygon", points)]
    if shape == "check":
        return [
            ("ellipse", (x - r, y - r, x + r, y + r)),
            ("line", ((x - 5, y), (x - 1, y + 4))),
            ("line", ((x - 1, y + 4), (x + 6, y - 5))),
        ]
    return [("ellipse", (x - r, y - r, x + r, y + r))]


@dataclass
class OverlayState:
    status_text: str = "Ready"
    active: bool = False
    mode: str = "execution"  # execution | teach
    paused: bool = False
    fg_color: tuple[int, int, int] = (0, 230, 180)
    bg_color: tuple[int, int, int] = (12, 20, 36)
    boxes: list[OverlayBox] = field(default_factory=list)
    companion_state: str = "idle"
    companion_pos: tuple[float, float] = (0.5, 0.06)


class _GdiObjectCache:
    """Cache GDI drawing resources for one paint frame at a time."""

    def __init__(self) -> None:
        self._objects: dict[tuple[Any, ...], Any] = {}
        self._used: set[tuple[Any, ...]] = set()

    def begin_frame(self) -> None:
        self._used.clear()

    def _get(self, key: tuple[Any, ...], create: Any) -> Any:
        handle = self._objects.get(key)
        if handle is None:
            handle = create()
            if not handle:
                raise RuntimeError(f"Unable to create GDI object: {key[0]}")
            self._objects[key] = handle
        self._used.add(key)
        return handle

    @staticmethod
    def _delete(win32gui: Any, handle: Any) -> None:
        result = win32gui.DeleteObject(handle)
        if result is False or result == 0:
            raise OSError("DeleteObject failed for cached GDI object")

    def brush(self, win32gui: Any, color: int) -> Any:
        return self._get(("brush", color), lambda: win32gui.CreateSolidBrush(color))

    def pen(self, win32gui: Any, win32con: Any, width: int, color: int) -> Any:
        return self._get(
            ("pen", width, color),
            lambda: win32gui.CreatePen(win32con.PS_SOLID, width, color),
        )

    def font(
        self,
        win32gui: Any,
        win32con: Any,
        *,
        height: int = -16,
        face_name: str = "Segoe UI",
    ) -> Any:
        key = ("font", height, face_name, win32con.FW_NORMAL)

        def create_font() -> Any:
            logfont = win32gui.LOGFONT()
            logfont.lfHeight = height
            logfont.lfWidth = 0
            logfont.lfEscapement = 0
            logfont.lfOrientation = 0
            logfont.lfWeight = win32con.FW_NORMAL
            logfont.lfItalic = 0
            logfont.lfUnderline = 0
            logfont.lfStrikeOut = 0
            logfont.lfCharSet = win32con.DEFAULT_CHARSET
            logfont.lfOutPrecision = win32con.OUT_DEFAULT_PRECIS
            logfont.lfClipPrecision = win32con.CLIP_DEFAULT_PRECIS
            logfont.lfQuality = win32con.DEFAULT_QUALITY
            logfont.lfPitchAndFamily = win32con.DEFAULT_PITCH | win32con.FF_DONTCARE
            logfont.lfFaceName = face_name
            return win32gui.CreateFontIndirect(logfont)

        return self._get(
            key,
            create_font,
        )

    def end_frame(self, win32gui: Any) -> None:
        first_error: Exception | None = None
        for key in list(self._objects):
            if key in self._used:
                continue
            try:
                self._delete(win32gui, self._objects[key])
            except Exception as exc:  # noqa: BLE001
                first_error = first_error or exc
            else:
                del self._objects[key]
        self._used.clear()
        if first_error is not None:
            raise first_error

    def dispose(self, win32gui: Any) -> None:
        first_error: Exception | None = None
        for key, handle in list(self._objects.items()):
            try:
                self._delete(win32gui, handle)
            except Exception as exc:  # noqa: BLE001
                first_error = first_error or exc
            else:
                del self._objects[key]
        self._used.clear()
        if first_error is not None:
            raise first_error


@contextmanager
def _selected_object(win32gui: Any, dc: Any, handle: Any) -> Iterator[None]:
    previous = win32gui.SelectObject(dc, handle)
    try:
        yield
    finally:
        win32gui.SelectObject(dc, previous)


class ScreenOverlay:
    """Click-through Execution & Interactive Teach Win32 GDI overlay (no focus steal)."""

    def __init__(self, *, alpha: int = 238) -> None:
        self.alpha = max(60, min(255, int(alpha)))
        self._lock = threading.Lock()
        self._state = OverlayState()
        self._thread: Optional[threading.Thread] = None
        self._hwnd: int = 0
        self._ready = threading.Event()
        self._running = False
        self._last_draw_ms: float = 0.0
        self._error: Optional[str] = None
        self._wndproc_ref: Any = None
        self._bounds: tuple[int, int, int, int] = (0, 0, 1920, 1080)
        self._mem_dc: Any = None
        self._mem_bmp: Any = None
        self._old_bmp: Any = None
        self._dirty_rects: list[tuple[int, int, int, int]] = []
        self._gdi_cache = _GdiObjectCache()

    @property
    def error(self) -> Optional[str]:
        return self._error

    @property
    def last_draw_ms(self) -> float:
        return self._last_draw_ms

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def mode(self) -> str:
        with self._lock:
            return self._state.mode

    def list_annotations(self) -> list[dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            self._state.boxes = [b for b in self._state.boxes if b.expires_at > now]
            return [
                {
                    "id": b.ann_id,
                    "kind": b.kind,
                    "label": b.label,
                    "note_text": b.note_text,
                    "color": list(b.color),
                    "bg_color": list(b.bg_color),
                    "dismissible": b.dismissible,
                }
                for b in self._state.boxes
            ]

    def set_mode(self, mode: str) -> None:
        m = "teach" if str(mode or "").lower() in ("teach", "guide", "annotate") else "execution"
        with self._lock:
            self._state.mode = m
        self._sync_click_through_flag()
        self._trigger_repaint()

    def set_theme(self, fg_color: tuple[int, int, int], bg_color: Optional[tuple[int, int, int]] = None) -> None:
        with self._lock:
            self._state.fg_color = tuple(int(c) & 0xFF for c in fg_color)  # type: ignore[assignment]
            if bg_color is not None:
                self._state.bg_color = tuple(int(c) & 0xFF for c in bg_color)  # type: ignore[assignment]
        self._trigger_repaint()

    def apply_style_text(self, style_text: str) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
        fg, bg = parse_overlay_style(style_text)
        self.set_theme(fg, bg)
        return fg, bg

    def set_paused(self, paused: bool) -> None:
        with self._lock:
            self._state.paused = bool(paused)
            if paused:
                self._state.active = True
                self._state.companion_state = "paused"
        self._trigger_repaint()

    def set_companion(self, state: str, x_norm: Optional[float] = None, y_norm: Optional[float] = None) -> dict[str, Any]:
        """Move and restyle the flying state-signaling companion marker (7 states)."""
        key = str(state or "idle").strip().lower()
        if key not in COMPANION_STATES:
            key = "idle"
        with self._lock:
            self._state.companion_state = key
            if x_norm is not None and y_norm is not None:
                cx = max(0.02, min(0.98, float(x_norm)))
                cy = max(0.02, min(0.98, float(y_norm)))
                self._state.companion_pos = (cx, cy)
            self._state.active = key != "idle"
            pos = self._state.companion_pos
        self._trigger_repaint()
        color, shape = COMPANION_STATES[key]
        return {"state": key, "shape": shape, "color": list(color), "pos": list(pos)}

    @property
    def companion_info(self) -> dict[str, Any]:
        with self._lock:
            st = self._state.companion_state
            pos = self._state.companion_pos
        color, shape = COMPANION_STATES.get(st, COMPANION_STATES["idle"])
        return {"state": st, "shape": shape, "color": list(color), "pos": list(pos)}

    def _sync_click_through_flag(self) -> None:
        if IS_WINDOWS and self._hwnd:
            try:
                import win32api  # noqa: PLC0415

                win32api.PostMessage(self._hwnd, WM_OVERLAY_SET_STYLE, 0, 0)
            except Exception:  # noqa: BLE001
                pass

    def start(self, *, timeout_s: float = 2.0) -> bool:
        if not IS_WINDOWS:
            return False
        if self._running:
            return True
        ensure_dpi_awareness()
        self._bounds = get_virtual_screen_bounds()
        self._ready.clear()
        self._thread = threading.Thread(target=self._run_loop, name="jarvis-overlay", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=timeout_s)
        return self._running

    def stop(self) -> None:
        if not self._running:
            return
        self._running = False
        if IS_WINDOWS and self._hwnd:
            try:
                import win32api  # noqa: PLC0415

                win32api.PostMessage(self._hwnd, WM_OVERLAY_STOP, 0, 0)
            except Exception:  # noqa: BLE001
                pass
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None

    def _trigger_repaint(self) -> None:
        if IS_WINDOWS and self._hwnd:
            try:
                import win32api  # noqa: PLC0415

                win32api.PostMessage(self._hwnd, WM_OVERLAY_UPDATE, 0, 0)
            except Exception:  # noqa: BLE001
                pass

    def set_status(self, text: str, *, active: bool = True, paused: Optional[bool] = None) -> None:
        with self._lock:
            self._state.status_text = str(text or "Active")[:80]
            self._state.active = bool(active)
            if paused is not None:
                self._state.paused = bool(paused)
        self._trigger_repaint()

    def _append_annotation(self, box: OverlayBox) -> str:
        now = time.monotonic()
        with self._lock:
            self._state.boxes = [b for b in self._state.boxes if b.expires_at > now][-11:]
            self._state.boxes.append(box)
            self._state.active = True
        self._sync_click_through_flag()
        self._trigger_repaint()
        return box.ann_id

    def show_box(
        self,
        x_norm: float,
        y_norm: float,
        w_norm: float,
        h_norm: float,
        *,
        label: str = "",
        color: Optional[tuple[int, int, int]] = None,
        bg_color: Optional[tuple[int, int, int]] = None,
        arrow_from: Optional[tuple[float, float]] = None,
        ttl_ms: int = 1200,
        dismissible: bool = False,
    ) -> str:
        with self._lock:
            fg = color or self._state.fg_color
            bg = bg_color or self._state.bg_color
        return self._append_annotation(
            OverlayBox(
                x_norm=float(x_norm),
                y_norm=float(y_norm),
                w_norm=float(w_norm),
                h_norm=float(h_norm),
                label=str(label or "")[:64],
                color=fg,
                bg_color=bg,
                arrow_from=arrow_from,
                expires_at=time.monotonic() + max(0.05, ttl_ms / 1000.0),
                kind="box",
                dismissible=dismissible,
            )
        )

    def show_circle(
        self,
        x_norm: float,
        y_norm: float,
        r_norm: float = 0.035,
        *,
        label: str = "",
        color: Optional[tuple[int, int, int]] = None,
        bg_color: Optional[tuple[int, int, int]] = None,
        arrow_from: Optional[tuple[float, float]] = None,
        ttl_ms: int = 15000,
        dismissible: bool = True,
    ) -> str:
        with self._lock:
            fg = color or self._state.fg_color
            bg = bg_color or self._state.bg_color
            self._state.mode = "teach"
        r = max(0.01, min(0.25, float(r_norm)))
        return self._append_annotation(
            OverlayBox(
                x_norm=float(x_norm) - r,
                y_norm=float(y_norm) - r,
                w_norm=r * 2.0,
                h_norm=r * 2.0,
                label=str(label or "")[:64],
                color=fg,
                bg_color=bg,
                arrow_from=arrow_from,
                expires_at=time.monotonic() + max(0.2, ttl_ms / 1000.0),
                kind="circle",
                dismissible=dismissible,
            )
        )

    def show_arrow(
        self,
        x1_norm: float,
        y1_norm: float,
        x2_norm: float,
        y2_norm: float,
        *,
        label: str = "",
        color: Optional[tuple[int, int, int]] = None,
        bg_color: Optional[tuple[int, int, int]] = None,
        ttl_ms: int = 15000,
        dismissible: bool = True,
    ) -> str:
        with self._lock:
            fg = color or self._state.fg_color
            bg = bg_color or self._state.bg_color
            self._state.mode = "teach"
        return self._append_annotation(
            OverlayBox(
                x_norm=float(x2_norm) - 0.01,
                y_norm=float(y2_norm) - 0.01,
                w_norm=0.02,
                h_norm=0.02,
                label=str(label or "")[:64],
                color=fg,
                bg_color=bg,
                arrow_from=(float(x1_norm), float(y1_norm)),
                expires_at=time.monotonic() + max(0.2, ttl_ms / 1000.0),
                kind="arrow",
                dismissible=dismissible,
            )
        )

    def show_note(
        self,
        x_norm: float,
        y_norm: float,
        text: str,
        *,
        fg_color: Optional[tuple[int, int, int]] = None,
        bg_color: Optional[tuple[int, int, int]] = None,
        ttl_ms: int = 20000,
        dismissible: bool = True,
    ) -> str:
        with self._lock:
            fg = fg_color or self._state.fg_color
            bg = bg_color or self._state.bg_color
            self._state.mode = "teach"
        return self._append_annotation(
            OverlayBox(
                x_norm=float(x_norm),
                y_norm=float(y_norm),
                w_norm=0.22,
                h_norm=0.06,
                label="",
                note_text=str(text or "")[:240],
                color=fg,
                bg_color=bg,
                expires_at=time.monotonic() + max(0.2, ttl_ms / 1000.0),
                kind="note",
                dismissible=dismissible,
            )
        )

    def show_ink(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        *,
        label: str = "",
        color: Optional[tuple[int, int, int]] = None,
        ttl_ms: int = 1500,
    ) -> str:
        lx, rx = min(x1, x2), max(x1, x2)
        ty, by = min(y1, y2), max(y1, y2)
        return self.show_box(lx, ty, max(0.005, rx - lx), max(0.005, by - ty), label=label, color=color, ttl_ms=ttl_ms)

    def dismiss_annotation(self, ann_id: str) -> bool:
        with self._lock:
            before = len(self._state.boxes)
            self._state.boxes = [b for b in self._state.boxes if b.ann_id != ann_id]
            removed = len(self._state.boxes) < before
            if not self._state.boxes and self._state.mode == "teach":
                self._state.mode = "execution"
        if removed:
            self._sync_click_through_flag()
            self._trigger_repaint()
        return removed

    def hit_test_dismiss(self, x_px: int, y_px: int) -> Optional[str]:
        """Return annotation ID if (x_px, y_px) falls inside a tiny 18×18 px dismiss X corner."""
        now = time.monotonic()
        with self._lock:
            for b in reversed(self._state.boxes):
                if b.expires_at <= now or not b.dismissible or b.dismiss_rect_px is None:
                    continue
                x1, y1, x2, y2 = b.dismiss_rect_px
                if x1 <= x_px < x2 and y1 <= y_px < y2:
                    return b.ann_id
        return None

    def hit_test_result(self, x_px: int, y_px: int) -> int:
        """Accept only the dismiss affordance; return transparent everywhere else."""
        return HTCLIENT if self.hit_test_dismiss(x_px, y_px) is not None else HTTRANSPARENT

    def clear_annotations(self) -> int:
        with self._lock:
            cnt = len(self._state.boxes)
            self._state.boxes.clear()
            self._state.mode = "execution"
        self._sync_click_through_flag()
        self._trigger_repaint()
        return cnt

    def clear(self) -> None:
        with self._lock:
            self._state.boxes.clear()
            self._state.active = False
            self._state.paused = False
            self._state.mode = "execution"
        self._sync_click_through_flag()
        if IS_WINDOWS and self._hwnd:
            try:
                import win32api  # noqa: PLC0415

                win32api.PostMessage(self._hwnd, WM_OVERLAY_HIDE, 0, 0)
            except Exception:  # noqa: BLE001
                pass

    def hide(self) -> None:
        self.clear()

    def _draw_dismiss_x(self, win32gui: Any, win32con: Any, mem_dc: Any, x: int, y: int, fg_col: int, bg_col: int) -> tuple[int, int, int, int]:
        rect = (x, y, x + DISMISS_SIZE_PX, y + DISMISS_SIZE_PX)
        br = self._gdi_cache.brush(win32gui, bg_col)
        pen = self._gdi_cache.pen(win32gui, win32con, 2, fg_col)
        with (
            _selected_object(win32gui, mem_dc, br),
            _selected_object(win32gui, mem_dc, pen),
        ):
            win32gui.Rectangle(mem_dc, *rect)
            win32gui.MoveToEx(mem_dc, x + 5, y + 5)
            win32gui.LineTo(mem_dc, x + DISMISS_SIZE_PX - 4, y + DISMISS_SIZE_PX - 4)
            win32gui.MoveToEx(mem_dc, x + DISMISS_SIZE_PX - 5, y + 5)
            win32gui.LineTo(mem_dc, x + 4, y + DISMISS_SIZE_PX - 4)
        return rect

    def _paint_hwnd(self, hwnd: int) -> float:
        import win32con  # noqa: PLC0415
        import win32gui  # noqa: PLC0415

        t0 = time.perf_counter()
        left, top, width, height = self._bounds
        now = time.monotonic()
        with self._lock:
            self._state.boxes = [b for b in self._state.boxes if b.expires_at > now]
            boxes = list(self._state.boxes)
            status_text = self._state.status_text
            active = self._state.active
            paused = self._state.paused
            mode = self._state.mode
            theme_fg = self._state.fg_color
            theme_bg = self._state.bg_color

        hdc, ps = win32gui.BeginPaint(hwnd)
        old_font = None
        cache_frame_started = False
        try:
            self._gdi_cache.begin_frame()
            cache_frame_started = True
            key_col = _rgb(*COLOR_KEY_RGB)
            if self._mem_dc is None:
                self._mem_dc = win32gui.CreateCompatibleDC(hdc)
                self._mem_bmp = win32gui.CreateCompatibleBitmap(hdc, width, height)
                self._old_bmp = win32gui.SelectObject(self._mem_dc, self._mem_bmp)
                init_brush = self._gdi_cache.brush(win32gui, key_col)
                win32gui.FillRect(self._mem_dc, (0, 0, width, height), init_brush)
            mem_dc = self._mem_dc

            prev_rects = self._dirty_rects
            if prev_rects:
                key_brush = self._gdi_cache.brush(win32gui, key_col)
                for r in prev_rects:
                    win32gui.FillRect(mem_dc, r, key_brush)
            new_rects: list[tuple[int, int, int, int]] = []

            font = self._gdi_cache.font(win32gui, win32con)
            old_font = win32gui.SelectObject(mem_dc, font)
            win32gui.SetBkMode(mem_dc, win32con.TRANSPARENT)
            null_brush = win32gui.GetStockObject(win32con.NULL_BRUSH)
            old_brush = win32gui.SelectObject(mem_dc, null_brush)

            for box in boxes:
                bx, by = norm_to_px(box.x_norm, box.y_norm, self._bounds)
                ex, ey = norm_to_px(box.x_norm + box.w_norm, box.y_norm + box.h_norm, self._bounds)
                x1, y1 = bx - left, by - top
                x2, y2 = ex - left, ey - top
                fg_col = _rgb(*box.color)
                bg_col = _rgb(*box.bg_color)
                rx1, ry1, rx2, ry2 = x1 - 4, y1 - 4, x2 + 4, y2 + 4
                box.dismiss_rect_px = None

                if box.kind == "note":
                    card_w = max(180, min(420, max(len(box.note_text) * 8 + 32, 220)))
                    lines_est = max(1, (len(box.note_text) // 42) + 1)
                    card_h = max(38, lines_est * 20 + 18)
                    nx1 = max(8, min(width - card_w - 8, x1))
                    ny1 = max(48, min(height - card_h - 8, y1))
                    nx2, ny2 = nx1 + card_w, ny1 + card_h
                    br = self._gdi_cache.brush(win32gui, bg_col)
                    pen = self._gdi_cache.pen(win32gui, win32con, 2, fg_col)
                    with _selected_object(win32gui, mem_dc, br), _selected_object(win32gui, mem_dc, pen):
                        win32gui.RoundRect(mem_dc, nx1, ny1, nx2, ny2, 12, 12)
                    win32gui.SetTextColor(mem_dc, fg_col)
                    win32gui.DrawText(
                        mem_dc,
                        box.note_text,
                        -1,
                        (nx1 + 26, ny1 + 8, nx2 - 10, ny2 - 8),
                        win32con.DT_LEFT | win32con.DT_WORDBREAK,
                    )
                    if box.dismissible:
                        box.dismiss_rect_px = self._draw_dismiss_x(win32gui, win32con, mem_dc, nx1 + 3, ny1 + 3, fg_col, bg_col)
                    rx1, ry1, rx2, ry2 = nx1 - 4, ny1 - 4, nx2 + 4, ny2 + 4
                else:
                    pen = self._gdi_cache.pen(win32gui, win32con, 3, fg_col)
                    with _selected_object(win32gui, mem_dc, pen):
                        if box.kind == "circle":
                            win32gui.Ellipse(mem_dc, x1, y1, x2, y2)
                        elif box.kind == "box":
                            win32gui.Rectangle(mem_dc, x1, y1, x2, y2)

                        if box.arrow_from is not None:
                            ax, ay = norm_to_px(box.arrow_from[0], box.arrow_from[1], self._bounds)
                            ax -= left
                            ay -= top
                            cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
                            win32gui.MoveToEx(mem_dc, ax, ay)
                            win32gui.LineTo(mem_dc, cx, cy)
                            ang = math.atan2(cy - ay, cx - ax)
                            for delta in (2.6, -2.6):
                                hx = int(cx + 12 * math.cos(ang + delta))
                                hy = int(cy + 12 * math.sin(ang + delta))
                                win32gui.MoveToEx(mem_dc, cx, cy)
                                win32gui.LineTo(mem_dc, hx, hy)
                            rx1 = min(rx1, ax - 16)
                            ry1 = min(ry1, ay - 16)
                            rx2 = max(rx2, ax + 16)
                            ry2 = max(ry2, ay + 16)

                    if box.label:
                        pill_brush = self._gdi_cache.brush(win32gui, bg_col)
                        tw = max(56, len(box.label) * 8 + 30)
                        ty_top = max(4, y1 - 26)
                        win32gui.FillRect(mem_dc, (x1, ty_top, x1 + tw, ty_top + 22), pill_brush)
                        win32gui.SetTextColor(mem_dc, fg_col)
                        win32gui.DrawText(
                            mem_dc,
                            box.label,
                            -1,
                            (x1 + (22 if box.dismissible else 8), ty_top + 2, x1 + tw - 4, ty_top + 20),
                            win32con.DT_LEFT | win32con.DT_VCENTER | win32con.DT_SINGLELINE,
                        )
                        rx2 = max(rx2, x1 + tw + 4)
                        ry1 = min(ry1, ty_top - 4)
                        if box.dismissible:
                            box.dismiss_rect_px = self._draw_dismiss_x(win32gui, win32con, mem_dc, x1, ty_top + 2, fg_col, bg_col)
                    elif box.dismissible:
                        box.dismiss_rect_px = self._draw_dismiss_x(
                            win32gui, win32con, mem_dc, max(2, x1 - DISMISS_SIZE_PX), max(2, y1 - DISMISS_SIZE_PX), fg_col, bg_col
                        )
                        rx1 = min(rx1, x1 - DISMISS_SIZE_PX - 2)
                        ry1 = min(ry1, y1 - DISMISS_SIZE_PX - 2)

                new_rects.append((max(0, rx1), max(0, ry1), min(width, rx2), min(height, ry2)))

            win32gui.SelectObject(mem_dc, old_brush)

            if active:
                if paused:
                    pill_text = "[Paused — click Resume or Stop]"
                    border_rgb = (251, 191, 36)
                    txt_rgb = (251, 191, 36)
                elif mode == "teach":
                    pill_text = f"[Teach Guide: {status_text} | Click × to dismiss]"
                    border_rgb = theme_fg
                    txt_rgb = theme_fg
                else:
                    pill_text = f"[{status_text} | Esc×2 or Move Mouse to Pause]"
                    border_rgb = theme_fg
                    txt_rgb = theme_fg
                pw = min(width - 40, max(280, len(pill_text) * 8 + 28))
                ph = 30
                px1 = (width - pw) // 2
                py1 = 14
                bg_brush = self._gdi_cache.brush(win32gui, _rgb(*theme_bg))
                border_pen = self._gdi_cache.pen(win32gui, win32con, 2, _rgb(*border_rgb))
                with (
                    _selected_object(win32gui, mem_dc, bg_brush),
                    _selected_object(win32gui, mem_dc, border_pen),
                ):
                    win32gui.RoundRect(mem_dc, px1, py1, px1 + pw, py1 + ph, 14, 14)
                win32gui.SetTextColor(mem_dc, _rgb(*txt_rgb))
                win32gui.DrawText(
                    mem_dc,
                    pill_text,
                    -1,
                    (px1 + 10, py1 + 2, px1 + pw - 10, py1 + ph - 2),
                    win32con.DT_CENTER | win32con.DT_VCENTER | win32con.DT_SINGLELINE,
                )
                new_rects.append((max(0, px1 - 4), max(0, py1 - 4), min(width, px1 + pw + 4), min(height, py1 + ph + 4)))

            # Flying state-signaling companion marker (compact peripheral badge)
            with self._lock:
                c_state = self._state.companion_state
                c_pos = self._state.companion_pos
            if active and c_state in COMPANION_STATES:
                c_rgb, c_shape = COMPANION_STATES[c_state]
                c_col = _rgb(*c_rgb)
                mx, my = norm_to_px(c_pos[0], c_pos[1], self._bounds)
                mx -= left
                my -= top
                r = 10
                cb = self._gdi_cache.brush(win32gui, _rgb(*theme_bg))
                cp = self._gdi_cache.pen(win32gui, win32con, 2, c_col)
                with _selected_object(win32gui, mem_dc, cb), _selected_object(win32gui, mem_dc, cp):
                    for command, args in _companion_draw_commands(c_shape, mx, my, r):
                        if command == "ellipse":
                            win32gui.Ellipse(mem_dc, *args)
                        elif command == "ellipse_outline":
                            hollow_brush = win32gui.GetStockObject(win32con.HOLLOW_BRUSH)
                            with _selected_object(win32gui, mem_dc, hollow_brush):
                                win32gui.Ellipse(mem_dc, *args)
                        elif command == "rectangle":
                            win32gui.Rectangle(mem_dc, *args)
                        elif command == "polygon":
                            win32gui.Polygon(mem_dc, args)
                        elif command == "line":
                            start, end = args
                            win32gui.MoveToEx(mem_dc, *start)
                            win32gui.LineTo(mem_dc, *end)
                new_rects.append((max(0, mx - r - 4), max(0, my - r - 4), min(width, mx + r + 4), min(height, my + r + 4)))

            for r in _iter_unique_rects(prev_rects + new_rects):
                rw, rh = r[2] - r[0], r[3] - r[1]
                if rw > 0 and rh > 0:
                    win32gui.BitBlt(hdc, r[0], r[1], rw, rh, mem_dc, r[0], r[1], win32con.SRCCOPY)
            self._dirty_rects = new_rects
        finally:
            try:
                if old_font is not None:
                    win32gui.SelectObject(self._mem_dc, old_font)
            finally:
                try:
                    if cache_frame_started:
                        self._gdi_cache.end_frame(win32gui)
                finally:
                    win32gui.EndPaint(hwnd, ps)

        dt_ms = (time.perf_counter() - t0) * 1000.0
        self._last_draw_ms = dt_ms
        return dt_ms

    def _run_loop(self) -> None:
        import ctypes  # noqa: PLC0415
        import win32api  # noqa: PLC0415
        import win32con  # noqa: PLC0415
        import win32gui  # noqa: PLC0415

        class_name = f"JarvisHyperdriveOverlay_{id(self)}"
        hinst = win32api.GetModuleHandle(None)

        def _apply_ex_style(hwnd: int) -> None:
            with self._lock:
                want_transparent = _wants_ex_transparent(self._state.mode, self._state.boxes)
            ex = win32gui.GetWindowLong(hwnd, GWL_EXSTYLE)
            new_ex = _set_ex_transparent(ex, want_transparent)
            if new_ex == ex:
                return
            win32gui.SetWindowLong(hwnd, GWL_EXSTYLE, new_ex)

        def _wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == WM_ERASEBKGND:
                return 1
            if msg == WM_PAINT:
                self._paint_hwnd(hwnd)
                return 0
            if msg == WM_OVERLAY_SET_STYLE:
                _apply_ex_style(hwnd)
                return 0
            if msg == WM_NCHITTEST:
                sx = ctypes.c_short(lparam & 0xFFFF).value - self._bounds[0]
                sy = ctypes.c_short((lparam >> 16) & 0xFFFF).value - self._bounds[1]
                return self.hit_test_result(sx, sy)
            if msg == WM_LBUTTONDOWN:
                cx = ctypes.c_short(lparam & 0xFFFF).value
                cy = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                hit = self.hit_test_dismiss(cx, cy)
                if hit is not None:
                    self.dismiss_annotation(hit)
                return 0
            if msg == WM_OVERLAY_UPDATE:
                _apply_ex_style(hwnd)
                win32gui.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                win32gui.InvalidateRect(hwnd, None, False)
                win32gui.UpdateWindow(hwnd)
                return 0
            if msg == WM_OVERLAY_HIDE:
                _apply_ex_style(hwnd)
                win32gui.ShowWindow(hwnd, SW_HIDE)
                return 0
            if msg == WM_OVERLAY_STOP:
                win32gui.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                win32gui.PostQuitMessage(0)
                return 0
            return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

        atom = None
        try:
            self._wndproc_ref = _wndproc
            wc = win32gui.WNDCLASS()
            wc.lpszClassName = class_name
            wc.hInstance = hinst
            wc.lpfnWndProc = _wndproc
            wc.hCursor = win32gui.LoadCursor(0, win32con.IDC_ARROW)
            atom = win32gui.RegisterClass(wc)

            left, top, width, height = self._bounds
            ex_style = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
            hwnd = win32gui.CreateWindowEx(
                ex_style,
                class_name,
                "JARVIS Hyperdrive Overlay",
                WS_POPUP,
                left,
                top,
                width,
                height,
                0,
                0,
                hinst,
                None,
            )
            self._hwnd = int(hwnd)
            _apply_ex_style(hwnd)
            ctypes.windll.user32.SetLayeredWindowAttributes(
                self._hwnd, _rgb(*COLOR_KEY_RGB), self.alpha, LWA_COLORKEY | LWA_ALPHA
            )
            self._running = True
            self._ready.set()
            win32gui.PumpMessages()
        except Exception as exc:  # noqa: BLE001
            self._error = f"{type(exc).__name__}: {exc}"
            self._ready.set()
        finally:
            if self._mem_dc is not None:
                try:
                    if self._old_bmp is not None:
                        win32gui.SelectObject(self._mem_dc, self._old_bmp)
                    if self._mem_bmp is not None:
                        win32gui.DeleteObject(self._mem_bmp)
                    win32gui.DeleteDC(self._mem_dc)
                except Exception:  # noqa: BLE001
                    pass
                self._mem_dc = None
                self._mem_bmp = None
                self._old_bmp = None
            with suppress(Exception):
                self._gdi_cache.dispose(win32gui)
            self._gdi_cache = _GdiObjectCache()
            self._running = False
            self._hwnd = 0
            if atom is not None:
                try:
                    win32gui.UnregisterClass(atom, hinst)
                except Exception:  # noqa: BLE001
                    pass

"""Lightweight topmost click-through Win32 overlay for Hyperdrive desktop actions.

Renders target highlight boxes, optional arrows, and a compact status pill:
    [Active Step | Esc×2 or Move Mouse to Pause]

Extended styles:
  * WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE

Double-buffered GDI painting redraws in <2 ms without stealing focus.
"""

from __future__ import annotations

import math
import os
import threading
import time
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
WM_APP = 0x8000
WM_OVERLAY_UPDATE = WM_APP + 1
WM_OVERLAY_STOP = WM_APP + 2
WM_OVERLAY_HIDE = WM_APP + 3

COLOR_KEY_RGB = (255, 0, 255)  # Magenta chroma key (fully transparent)


def _rgb(r: int, g: int, b: int) -> int:
    return (int(r) & 0xFF) | ((int(g) & 0xFF) << 8) | ((int(b) & 0xFF) << 16)


@dataclass
class OverlayBox:
    x_norm: float
    y_norm: float
    w_norm: float
    h_norm: float
    label: str = ""
    color: tuple[int, int, int] = (0, 230, 180)
    arrow_from: Optional[tuple[float, float]] = None
    expires_at: float = 0.0


@dataclass
class OverlayState:
    status_text: str = "Ready"
    active: bool = False
    boxes: list[OverlayBox] = field(default_factory=list)


class ScreenOverlay:
    """Click-through topmost Win32 GDI overlay window (no focus steal, <2 ms draw)."""

    def __init__(self, *, alpha: int = 235) -> None:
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
        # Persistent back-buffer GDI objects (reused across paints for <2 ms redraw)
        self._mem_dc: Any = None
        self._mem_bmp: Any = None
        self._old_bmp: Any = None
        self._dirty_rects: list[tuple[int, int, int, int]] = []

    @property
    def error(self) -> Optional[str]:
        return self._error

    @property
    def last_draw_ms(self) -> float:
        return self._last_draw_ms

    @property
    def is_running(self) -> bool:
        return self._running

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

    def set_status(self, text: str, *, active: bool = True) -> None:
        with self._lock:
            self._state.status_text = str(text or "Active")[:80]
            self._state.active = bool(active)
        self._trigger_repaint()

    def show_box(
        self,
        x_norm: float,
        y_norm: float,
        w_norm: float,
        h_norm: float,
        *,
        label: str = "",
        color: tuple[int, int, int] = (0, 230, 180),
        arrow_from: Optional[tuple[float, float]] = None,
        ttl_ms: int = 1200,
    ) -> None:
        exp = time.monotonic() + max(0.05, ttl_ms / 1000.0)
        box = OverlayBox(
            x_norm=float(x_norm),
            y_norm=float(y_norm),
            w_norm=float(w_norm),
            h_norm=float(h_norm),
            label=str(label or "")[:64],
            color=color,
            arrow_from=arrow_from,
            expires_at=exp,
        )
        with self._lock:
            now = time.monotonic()
            self._state.boxes = [b for b in self._state.boxes if b.expires_at > now][-7:]
            self._state.boxes.append(box)
            self._state.active = True
        self._trigger_repaint()

    def show_ink(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        *,
        label: str = "",
        color: tuple[int, int, int] = (0, 230, 180),
        ttl_ms: int = 1500,
    ) -> None:
        lx, rx = min(x1, x2), max(x1, x2)
        ty, by = min(y1, y2), max(y1, y2)
        self.show_box(lx, ty, max(0.005, rx - lx), max(0.005, by - ty), label=label, color=color, ttl_ms=ttl_ms)

    def clear(self) -> None:
        with self._lock:
            self._state.boxes.clear()
            self._state.active = False
        if IS_WINDOWS and self._hwnd:
            try:
                import win32api  # noqa: PLC0415

                win32api.PostMessage(self._hwnd, WM_OVERLAY_HIDE, 0, 0)
            except Exception:  # noqa: BLE001
                pass

    def hide(self) -> None:
        self.clear()

    def _paint_hwnd(self, hwnd: int) -> float:
        """Double-buffered GDI paint of boxes, arrows, and compact top status pill."""
        import ctypes  # noqa: PLC0415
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

        hdc, ps = win32gui.BeginPaint(hwnd)
        try:
            key_col = _rgb(*COLOR_KEY_RGB)
            if self._mem_dc is None:
                self._mem_dc = win32gui.CreateCompatibleDC(hdc)
                self._mem_bmp = win32gui.CreateCompatibleBitmap(hdc, width, height)
                self._old_bmp = win32gui.SelectObject(self._mem_dc, self._mem_bmp)
                init_brush = win32gui.CreateSolidBrush(key_col)
                win32gui.FillRect(self._mem_dc, (0, 0, width, height), init_brush)
                win32gui.DeleteObject(init_brush)
            mem_dc = self._mem_dc

            # Erase only previously drawn rects (<0.2 ms vs full-screen 1080p fill)
            prev_rects = self._dirty_rects
            if prev_rects:
                key_brush = win32gui.CreateSolidBrush(key_col)
                for r in prev_rects:
                    win32gui.FillRect(mem_dc, r, key_brush)
                win32gui.DeleteObject(key_brush)
            new_rects: list[tuple[int, int, int, int]] = []

            win32gui.SetBkMode(mem_dc, win32con.TRANSPARENT)

            # Draw target highlight boxes + optional arrows
            null_brush = win32gui.GetStockObject(win32con.NULL_BRUSH)
            old_brush = win32gui.SelectObject(mem_dc, null_brush)
            for box in boxes:
                bx, by = norm_to_px(box.x_norm, box.y_norm, self._bounds)
                ex, ey = norm_to_px(box.x_norm + box.w_norm, box.y_norm + box.h_norm, self._bounds)
                x1, y1 = bx - left, by - top
                x2, y2 = ex - left, ey - top
                col = _rgb(*box.color)
                pen = win32gui.CreatePen(win32con.PS_SOLID, 3, col)
                old_pen = win32gui.SelectObject(mem_dc, pen)
                win32gui.Rectangle(mem_dc, x1, y1, x2, y2)
                rx1, ry1, rx2, ry2 = x1 - 4, y1 - 4, x2 + 4, y2 + 4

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

                win32gui.SelectObject(mem_dc, old_pen)
                win32gui.DeleteObject(pen)

                if box.label:
                    pill_brush = win32gui.CreateSolidBrush(_rgb(12, 20, 36))
                    tw = max(48, len(box.label) * 8 + 16)
                    ty_top = max(4, y1 - 24)
                    win32gui.FillRect(mem_dc, (x1, ty_top, x1 + tw, ty_top + 22), pill_brush)
                    win32gui.DeleteObject(pill_brush)
                    win32gui.SetTextColor(mem_dc, col)
                    win32gui.DrawText(mem_dc, box.label, -1, (x1 + 8, ty_top + 2, x1 + tw - 4, ty_top + 20), win32con.DT_LEFT | win32con.DT_VCENTER | win32con.DT_SINGLELINE)
                    rx2 = max(rx2, x1 + tw + 4)
                    ry1 = min(ry1, ty_top - 2)
                new_rects.append((max(0, rx1), max(0, ry1), min(width, rx2), min(height, ry2)))

            win32gui.SelectObject(mem_dc, old_brush)

            # Draw compact top-center status pill
            if active:
                pill_text = f"[{status_text} | Esc×2 or Move Mouse to Pause]"
                pw = min(width - 40, max(280, len(pill_text) * 8 + 28))
                ph = 30
                px1 = (width - pw) // 2
                py1 = 14
                bg_brush = win32gui.CreateSolidBrush(_rgb(9, 16, 31))
                border_pen = win32gui.CreatePen(win32con.PS_SOLID, 2, _rgb(0, 230, 180))
                old_pen = win32gui.SelectObject(mem_dc, border_pen)
                old_br = win32gui.SelectObject(mem_dc, bg_brush)
                win32gui.RoundRect(mem_dc, px1, py1, px1 + pw, py1 + ph, 14, 14)
                win32gui.SelectObject(mem_dc, old_br)
                win32gui.SelectObject(mem_dc, old_pen)
                win32gui.DeleteObject(bg_brush)
                win32gui.DeleteObject(border_pen)
                win32gui.SetTextColor(mem_dc, _rgb(94, 234, 212))
                win32gui.DrawText(
                    mem_dc,
                    pill_text,
                    -1,
                    (px1 + 10, py1 + 2, px1 + pw - 10, py1 + ph - 2),
                    win32con.DT_CENTER | win32con.DT_VCENTER | win32con.DT_SINGLELINE,
                )
                new_rects.append((max(0, px1 - 4), max(0, py1 - 4), min(width, px1 + pw + 4), min(height, py1 + ph + 4)))

            # Blit only union of erased + newly drawn rects
            for r in prev_rects + new_rects:
                rw, rh = r[2] - r[0], r[3] - r[1]
                if rw > 0 and rh > 0:
                    win32gui.BitBlt(hdc, r[0], r[1], rw, rh, mem_dc, r[0], r[1], win32con.SRCCOPY)
            self._dirty_rects = new_rects
        finally:
            win32gui.EndPaint(hwnd, ps)

        dt_ms = (time.perf_counter() - t0) * 1000.0
        self._last_draw_ms = dt_ms
        # Suppress unused warning on ctypes import if needed
        _ = ctypes
        return dt_ms

    def _run_loop(self) -> None:
        import ctypes  # noqa: PLC0415
        import win32api  # noqa: PLC0415
        import win32con  # noqa: PLC0415
        import win32gui  # noqa: PLC0415

        class_name = f"JarvisHyperdriveOverlay_{id(self)}"
        hinst = win32api.GetModuleHandle(None)

        def _wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == WM_ERASEBKGND:
                return 1
            if msg == WM_PAINT:
                self._paint_hwnd(hwnd)
                return 0
            if msg == WM_OVERLAY_UPDATE:
                win32gui.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                win32gui.InvalidateRect(hwnd, None, False)
                win32gui.UpdateWindow(hwnd)
                return 0
            if msg == WM_OVERLAY_HIDE:
                win32gui.ShowWindow(hwnd, SW_HIDE)
                return 0
            if msg == WM_OVERLAY_STOP:
                win32gui.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                win32gui.PostQuitMessage(0)
                return 0
            return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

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
            # Apply magenta chroma key + alpha for crisp click-through overlay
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
            self._running = False
            self._hwnd = 0
            try:
                win32gui.UnregisterClass(atom, hinst)
            except Exception:  # noqa: BLE001
                pass

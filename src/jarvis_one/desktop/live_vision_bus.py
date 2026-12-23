"""Adaptive 1–4 FPS in-RAM screen vision bus with <2 ms dirty-rect diffs & Privacy Blinder.

Properties:
  * 0% idle CPU/RAM: capture thread runs ONLY while active (`start()` / context manager).
  * Backend priority: DXGI (`dxcam`) -> `mss` -> zero-disk Win32 GDI `BitBlt` DIB section.
  * In-RAM ring buffer (`deque(maxlen=16)`), ZERO disk writes.
  * `<2 ms` downsampled dirty bounding box calculation (`compute_dirty_rect`).
  * `wait_for_visual_change(region, timeout_ms=1500)` wakes immediately on pixel change.
  * `crop_for_vision(frame, region, max_size=512)` caps visual fallbacks to <=512 px.
  * Privacy Blinder auto-redacts frames when sensitive apps/titles are in the foreground.
"""

from __future__ import annotations

import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Optional

import numpy as np

try:
    import cv2  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - optional on headless CI without OpenCV
    cv2 = None  # type: ignore[assignment]

from .privacy_guard import PrivacyBlinder
from .win32_actuation import ensure_dpi_awareness, get_virtual_screen_bounds

IS_WINDOWS = os.name == "nt"


def dxcam_region_from_bounds(bounds: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """Convert (left, top, width, height) to dxcam's (left, top, right, bottom) region."""
    left, top, width, height = bounds
    return (int(left), int(top), int(left + max(1, width)), int(top + max(1, height)))


@dataclass
class DirtyRect:
    changed: bool
    change_ratio: float
    bbox_norm: Optional[tuple[float, float, float, float]]  # (x, y, w, h)
    bbox_px: Optional[tuple[int, int, int, int]]  # (x1, y1, x2, y2)
    diff_ms: float


@dataclass
class FramePacket:
    frame: np.ndarray  # BGR uint8 HxWx3 (black placeholder when redacted)
    timestamp: float
    backend: str
    redacted: bool = False
    redacted_reason: str = ""
    dirty: Optional[DirtyRect] = None


def compute_dirty_rect(
    prev_bgr: Optional[np.ndarray],
    curr_bgr: np.ndarray,
    *,
    pixel_threshold: int = 18,
    min_change_ratio: float = 0.002,
    sample_w: int = 160,
    sample_h: int = 90,
) -> DirtyRect:
    """Compute dirty bounding box between two frames in <2 ms using fast downsampled absdiff."""
    t0 = time.perf_counter()
    if prev_bgr is None or prev_bgr.shape != curr_bgr.shape:
        h, w = curr_bgr.shape[:2]
        return DirtyRect(
            changed=True,
            change_ratio=1.0,
            bbox_norm=(0.0, 0.0, 1.0, 1.0),
            bbox_px=(0, 0, w, h),
            diff_ms=round((time.perf_counter() - t0) * 1000.0, 3),
        )
    h, w = curr_bgr.shape[:2]
    # Fast nearest-neighbor downsample (sub-millisecond at 1080p)
    step_y = max(1, h // sample_h)
    step_x = max(1, w // sample_w)
    p_small = prev_bgr[::step_y, ::step_x]
    c_small = curr_bgr[::step_y, ::step_x]
    # Pure NumPy uint8 branchless absdiff on ~160x90 avoids cold OpenCV threadpool init (<0.4 ms)
    diff = np.maximum(p_small, c_small) - np.minimum(p_small, c_small)
    gray = diff.max(axis=2)
    mask = gray >= pixel_threshold
    changed_count = int(mask.sum())
    total = max(1, int(mask.size))
    ratio = changed_count / total
    if ratio < min_change_ratio or changed_count == 0:
        return DirtyRect(
            changed=False,
            change_ratio=ratio,
            bbox_norm=None,
            bbox_px=None,
            diff_ms=round((time.perf_counter() - t0) * 1000.0, 3),
        )
    ys, xs = np.nonzero(mask)
    sh, sw = mask.shape
    x1n = float(xs.min()) / sw
    y1n = float(ys.min()) / sh
    x2n = float(xs.max() + 1) / sw
    y2n = float(ys.max() + 1) / sh
    return DirtyRect(
        changed=True,
        change_ratio=ratio,
        bbox_norm=(x1n, y1n, max(0.0, x2n - x1n), max(0.0, y2n - y1n)),
        bbox_px=(int(x1n * w), int(y1n * h), int(x2n * w), int(y2n * h)),
        diff_ms=round((time.perf_counter() - t0) * 1000.0, 3),
    )


def crop_for_vision(
    frame_bgr: np.ndarray,
    region_norm: Optional[tuple[float, float, float, float]] = None,
    *,
    max_size: int = 512,
    pad_norm: float = 0.02,
) -> np.ndarray:
    """Crop to normalized (x, y, w, h) dirty/active region and cap longest side to <= max_size."""
    h, w = frame_bgr.shape[:2]
    if region_norm is not None:
        rx, ry, rw, rh = region_norm
        x1 = max(0, int((rx - pad_norm) * w))
        y1 = max(0, int((ry - pad_norm) * h))
        x2 = min(w, int((rx + rw + pad_norm) * w))
        y2 = min(h, int((ry + rh + pad_norm) * h))
        if x2 > x1 + 4 and y2 > y1 + 4:
            crop = frame_bgr[y1:y2, x1:x2]
        else:
            crop = frame_bgr
    else:
        crop = frame_bgr
    ch, cw = crop.shape[:2]
    longest = max(ch, cw)
    if longest > max_size:
        scale = float(max_size) / float(longest)
        nw = max(1, int(round(cw * scale)))
        nh = max(1, int(round(ch * scale)))
        if cv2 is not None:
            crop = cv2.resize(crop, (nw, nh), interpolation=cv2.INTER_AREA)
        else:
            from PIL import Image  # noqa: PLC0415

            crop = np.asarray(Image.fromarray(crop).resize((nw, nh)))
    return crop


def _capture_gdi_bgr(bounds: tuple[int, int, int, int]) -> np.ndarray:
    """Zero-disk Win32 GDI BitBlt screen capture directly into a BGR numpy array."""
    import win32con  # noqa: PLC0415
    import win32gui  # noqa: PLC0415
    import win32ui  # noqa: PLC0415

    left, top, width, height = bounds
    hdesktop = win32gui.GetDesktopWindow()
    desktop_dc = win32gui.GetWindowDC(hdesktop)
    img_dc = win32ui.CreateDCFromHandle(desktop_dc)
    mem_dc = img_dc.CreateCompatibleDC()
    bmp = win32ui.CreateBitmap()
    bmp.CreateCompatibleBitmap(img_dc, width, height)
    old_bmp = mem_dc.SelectObject(bmp)
    try:
        mem_dc.BitBlt((0, 0), (width, height), img_dc, (left, top), win32con.SRCCOPY)
        raw = bmp.GetBitmapBits(True)
        bgra = np.frombuffer(raw, dtype=np.uint8).reshape((height, width, 4))
        return bgra[:, :, :3].copy()
    finally:
        mem_dc.SelectObject(old_bmp)
        win32gui.DeleteObject(bmp.GetHandle())
        mem_dc.DeleteDC()
        img_dc.DeleteDC()
        win32gui.ReleaseDC(hdesktop, desktop_dc)


class LiveVisionBus:
    """Adaptive 1–4 FPS in-RAM desktop frame bus (0% idle CPU/RAM, zero disk writes)."""

    def __init__(
        self,
        *,
        ring_size: int = 16,
        min_fps: float = 1.0,
        max_fps: float = 4.0,
        privacy_blinder: Optional[PrivacyBlinder] = None,
        capture_fn: Optional[Callable[[], np.ndarray]] = None,
    ) -> None:
        self.ring_size = max(2, int(ring_size))
        self.min_fps = max(0.5, float(min_fps))
        self.max_fps = max(self.min_fps, float(max_fps))
        self.privacy_blinder = privacy_blinder or PrivacyBlinder()
        self._explicit_capture_fn = capture_fn

        self._ring: deque[FramePacket] = deque(maxlen=self.ring_size)
        self._cond = threading.Condition()
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._current_fps = self.min_fps
        self._backend_name = "none"
        self._dxcam_cam: Any = None
        self._mss_ctx: Any = None
        self._bounds: tuple[int, int, int, int] = (0, 0, 1920, 1080)

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def backend_name(self) -> str:
        return self._backend_name

    @property
    def current_fps(self) -> float:
        return self._current_fps

    def _init_backend(self) -> str:
        if self._explicit_capture_fn is not None:
            return "injected"
        if not IS_WINDOWS:
            return "unavailable"
        ensure_dpi_awareness()
        self._bounds = get_virtual_screen_bounds()
        # 1. DXGI Desktop Duplication via dxcam
        try:
            import dxcam  # type: ignore[import-not-found]  # noqa: PLC0415

            region = dxcam_region_from_bounds(self._bounds)
            try:
                self._dxcam_cam = dxcam.create(output_color="BGR", region=region)
            except TypeError:
                # Compatibility with dxcam releases that predate the region argument.
                self._dxcam_cam = dxcam.create(output_color="BGR")
            if self._dxcam_cam is not None:
                return "dxcam_dxgi"
        except Exception:  # noqa: BLE001
            self._dxcam_cam = None
        # 2. mss fallback
        try:
            import mss  # type: ignore[import-not-found]  # noqa: PLC0415

            self._mss_ctx = mss.mss()
            return "mss"
        except Exception:  # noqa: BLE001
            self._mss_ctx = None
        # 3. Native zero-disk Win32 GDI BitBlt fallback
        return "win32_gdi"

    def _grab_raw(self) -> np.ndarray:
        if self._explicit_capture_fn is not None:
            return self._explicit_capture_fn()
        if self._dxcam_cam is not None:
            try:
                try:
                    frame = self._dxcam_cam.grab(new_frame_only=False, copy=False)
                except TypeError:
                    # Older dxcam versions do not expose the latest-frame options.
                    frame = self._dxcam_cam.grab()
                if frame is not None:
                    return frame
            except Exception:  # noqa: BLE001
                try:
                    self._dxcam_cam.stop()
                except Exception:  # noqa: BLE001
                    pass
                self._dxcam_cam = None
                self._backend_name = "mss" if self._mss_ctx is not None else "fallback"
        if self._mss_ctx is not None:
            left, top, width, height = self._bounds
            mon = {"left": int(left), "top": int(top), "width": int(width), "height": int(height)}
            raw = np.asarray(self._mss_ctx.grab(mon), dtype=np.uint8)
            return raw[:, :, :3].copy()
        if IS_WINDOWS:
            return _capture_gdi_bgr(self._bounds)
        raise RuntimeError("No screen capture backend available on this platform")

    def capture_once(self) -> FramePacket:
        """Capture one frame on demand, applying Privacy Blinder redaction and dirty diff."""
        if self._backend_name == "none":
            self._backend_name = self._init_backend()
        ts = time.monotonic()
        decision = self.privacy_blinder.check_foreground()
        if decision.blocked:
            placeholder = np.zeros((180, 320, 3), dtype=np.uint8)
            pkt = FramePacket(
                frame=placeholder,
                timestamp=ts,
                backend=self._backend_name,
                redacted=True,
                redacted_reason=decision.reason,
                dirty=DirtyRect(False, 0.0, None, None, 0.0),
            )
            with self._cond:
                self._ring.append(pkt)
                self._cond.notify_all()
            return pkt

        try:
            # Backends may recycle their output buffers; the ring owns each snapshot.
            frame = np.asarray(self._grab_raw()).copy()
        except Exception as exc:  # noqa: BLE001
            placeholder = np.zeros((180, 320, 3), dtype=np.uint8)
            return FramePacket(
                frame=placeholder,
                timestamp=ts,
                backend=self._backend_name,
                redacted=True,
                redacted_reason=f"capture_unavailable:{exc}",
                dirty=DirtyRect(False, 0.0, None, None, 0.0),
            )
        with self._cond:
            prev = self._ring[-1].frame if (self._ring and not self._ring[-1].redacted) else None
        dirty = compute_dirty_rect(prev, frame)
        pkt = FramePacket(
            frame=frame,
            timestamp=ts,
            backend=self._backend_name,
            redacted=False,
            dirty=dirty,
        )
        with self._cond:
            self._ring.append(pkt)
            self._cond.notify_all()
        # Adaptive FPS: bump to max_fps on visual activity, decay smoothly toward min_fps when idle
        if dirty.changed:
            self._current_fps = self.max_fps
        else:
            self._current_fps = max(self.min_fps, self._current_fps * 0.7)
        return pkt

    def start(self) -> bool:
        if self._running:
            return True
        self._backend_name = self._init_backend()
        if self._backend_name == "unavailable":
            return False
        self._running = True
        self._current_fps = self.max_fps
        self._thread = threading.Thread(target=self._loop, name="jarvis-vision-bus", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._running = False
        with self._cond:
            self._cond.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        # Release ring & capture backends so idle RAM/CPU drops back to 0%.
        with self._cond:
            self._ring.clear()
        if self._dxcam_cam is not None:
            try:
                self._dxcam_cam.stop()
            except Exception:  # noqa: BLE001
                pass
            self._dxcam_cam = None
        if self._mss_ctx is not None:
            try:
                self._mss_ctx.close()
            except Exception:  # noqa: BLE001
                pass
            self._mss_ctx = None
        self._backend_name = "none"

    def __enter__(self) -> "LiveVisionBus":
        self.start()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.stop()

    def _loop(self) -> None:
        while self._running:
            t0 = time.monotonic()
            try:
                self.capture_once()
            except Exception:  # noqa: BLE001
                time.sleep(0.25)
                continue
            period = 1.0 / max(self.min_fps, self._current_fps)
            elapsed = time.monotonic() - t0
            rem = period - elapsed
            if rem > 0.005:
                with self._cond:
                    self._cond.wait(timeout=rem)

    def latest(self) -> Optional[FramePacket]:
        with self._cond:
            return self._ring[-1] if self._ring else None

    def wait_for_visual_change(
        self,
        region: Optional[tuple[float, float, float, float]] = None,
        *,
        timeout_ms: int = 1500,
        min_change_ratio: float = 0.003,
        pixel_threshold: int = 18,
    ) -> dict[str, Any]:
        """Block until the specified normalized region changes visually or timeout expires."""
        t0 = time.monotonic()
        deadline = t0 + max(0.05, timeout_ms / 1000.0)
        base_pkt = self.latest()
        if base_pkt is None:
            base_pkt = self.capture_once()
        if base_pkt.redacted:
            return {"changed": False, "redacted": True, "reason": base_pkt.redacted_reason, "elapsed_ms": 0.0}

        base_crop = crop_for_vision(base_pkt.frame, region, max_size=512, pad_norm=0.0)
        while time.monotonic() < deadline:
            if not self._running:
                pkt = self.capture_once()
            else:
                with self._cond:
                    if self._ring and self._ring[-1].timestamp > base_pkt.timestamp:
                        pkt = self._ring[-1]
                    else:
                        rem = max(0.01, min(0.25, deadline - time.monotonic()))
                        self._cond.wait(timeout=rem)
                        pkt = self._ring[-1] if self._ring else None
            if pkt is None or pkt.timestamp <= base_pkt.timestamp:
                continue
            if pkt.redacted:
                return {"changed": False, "redacted": True, "reason": pkt.redacted_reason, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2)}
            curr_crop = crop_for_vision(pkt.frame, region, max_size=512, pad_norm=0.0)
            diff = compute_dirty_rect(base_crop, curr_crop, pixel_threshold=pixel_threshold, min_change_ratio=min_change_ratio)
            if diff.changed:
                return {
                    "changed": True,
                    "change_ratio": round(diff.change_ratio, 4),
                    "bbox_norm": diff.bbox_norm,
                    "diff_ms": diff.diff_ms,
                    "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
                }
            if not self._running:
                time.sleep(0.05)
        return {
            "changed": False,
            "timeout": True,
            "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
        }

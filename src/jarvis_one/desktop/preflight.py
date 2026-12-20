"""Fast (<15 ms) Stale-Screen Preflight Stability Gate (Phase F).

Verifies target HWND existence, element/window bounding-box drift (<= 12 px),
DXGI/GDI region quiescence (<= 2 consecutive busy frames), and optional browser
Playwright readiness (`document.readyState == "complete"` + no active layout shift)
before firing any click or UIA invoke.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any, Optional

IS_WINDOWS = os.name == "nt"


@dataclass(frozen=True)
class PreflightResult:
    ok: bool
    stale: bool
    reason: str = ""
    drift_px: float = 0.0
    busy_frames: int = 0
    latency_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "stale": self.stale,
            "reason": self.reason,
            "drift_px": round(self.drift_px, 2),
            "busy_frames": self.busy_frames,
            "latency_ms": round(self.latency_ms, 3),
        }


def _rect_drift_px(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    acx, acy = (a[0] + a[2]) * 0.5, (a[1] + a[3]) * 0.5
    bcx, bcy = (b[0] + b[2]) * 0.5, (b[1] + b[3]) * 0.5
    return float(((acx - bcx) ** 2 + (acy - bcy) ** 2) ** 0.5)


class PreflightGate:
    """Sub-15 ms pre-action stability & staleness checker."""

    def __init__(
        self,
        *,
        max_drift_px: float = 12.0,
        max_busy_frames: int = 2,
        max_layout_shift: float = 0.05,
    ) -> None:
        self.max_drift_px = float(max_drift_px)
        self.max_busy_frames = int(max_busy_frames)
        self.max_layout_shift = float(max_layout_shift)

    def check_desktop_target(
        self,
        *,
        hwnd: Optional[int] = None,
        expected_rect_px: Optional[tuple[int, int, int, int]] = None,
        current_rect_px: Optional[tuple[int, int, int, int]] = None,
        busy_frames: int = 0,
        is_window_fn: Optional[Any] = None,
        get_rect_fn: Optional[Any] = None,
    ) -> PreflightResult:
        t0 = time.perf_counter()
        if hwnd is not None and int(hwnd):
            if is_window_fn is not None:
                alive = bool(is_window_fn(int(hwnd)))
            elif IS_WINDOWS:
                import win32gui  # noqa: PLC0415

                alive = bool(win32gui.IsWindow(int(hwnd)))
            else:
                alive = True
            if not alive:
                return PreflightResult(
                    ok=False,
                    stale=True,
                    reason=f"target_hwnd_closed:{hwnd}",
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                )

        drift = 0.0
        if expected_rect_px is not None:
            curr = current_rect_px
            if curr is None and hwnd is not None and int(hwnd):
                if get_rect_fn is not None:
                    curr = tuple(get_rect_fn(int(hwnd)))
                elif IS_WINDOWS:
                    import win32gui  # noqa: PLC0415

                    try:
                        curr = tuple(int(v) for v in win32gui.GetWindowRect(int(hwnd)))  # type: ignore[assignment]
                    except Exception:  # noqa: BLE001
                        curr = None
            if curr is not None:
                drift = _rect_drift_px(expected_rect_px, curr)
                if drift > self.max_drift_px:
                    return PreflightResult(
                        ok=False,
                        stale=True,
                        reason=f"target_bbox_drift:{drift:.1f}px>{self.max_drift_px:.1f}px",
                        drift_px=drift,
                        busy_frames=int(busy_frames),
                        latency_ms=(time.perf_counter() - t0) * 1000.0,
                    )

        if int(busy_frames) > self.max_busy_frames:
            return PreflightResult(
                ok=False,
                stale=True,
                reason=f"region_unsettled:{busy_frames}_busy_frames",
                drift_px=drift,
                busy_frames=int(busy_frames),
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

        return PreflightResult(
            ok=True,
            stale=False,
            drift_px=drift,
            busy_frames=int(busy_frames),
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )

    def check_browser_ready(self, state: dict[str, Any]) -> PreflightResult:
        """Verify Playwright DOM readiness (`document.readyState == 'complete'`) & layout stability."""
        t0 = time.perf_counter()
        ready_state = str(state.get("readyState") or state.get("ready_state") or "").lower()
        shift = float(state.get("layoutShift") or state.get("layout_shift") or 0.0)
        if ready_state and ready_state != "complete":
            return PreflightResult(
                ok=False,
                stale=True,
                reason=f"document_not_ready:{ready_state}",
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )
        if shift > self.max_layout_shift:
            return PreflightResult(
                ok=False,
                stale=True,
                reason=f"active_layout_shift:{shift:.3f}>{self.max_layout_shift:.3f}",
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )
        return PreflightResult(ok=True, stale=False, latency_ms=(time.perf_counter() - t0) * 1000.0)

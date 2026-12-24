from __future__ import annotations

from types import SimpleNamespace

import numpy as np

from jarvis_one.desktop.live_vision_bus import LiveVisionBus


class _AllowAllBlinder:
    def check_foreground(self) -> SimpleNamespace:
        return SimpleNamespace(blocked=False, reason="")


def test_dxcam_latest_frame_is_snapshotted_before_ring_storage() -> None:
    shared_frame = np.zeros((8, 8, 3), dtype=np.uint8)
    calls: list[tuple[bool, bool]] = []

    class _Dxcam:
        def grab(self, *, new_frame_only: bool, copy: bool) -> np.ndarray:
            calls.append((new_frame_only, copy))
            return shared_frame

    bus = LiveVisionBus(privacy_blinder=_AllowAllBlinder())  # type: ignore[arg-type]
    bus._dxcam_cam = _Dxcam()
    bus._backend_name = "dxcam_dxgi"

    first = bus.capture_once()
    shared_frame[:] = 255

    assert calls == [(False, False)]
    assert first.frame.flags.owndata
    assert np.all(first.frame == 0)

    second = bus.capture_once()
    assert np.all(second.frame == 255)
    assert np.all(first.frame == 0)


def test_privacy_redaction_skips_capture_and_stop_releases_dxcam() -> None:
    class _BlockedBlinder:
        def check_foreground(self) -> SimpleNamespace:
            return SimpleNamespace(blocked=True, reason="sensitive_window")

    class _Dxcam:
        stopped = False

        def grab(self, **_kwargs: object) -> np.ndarray:
            raise AssertionError("capture must not run while privacy redaction is active")

        def stop(self) -> None:
            self.stopped = True

    camera = _Dxcam()
    bus = LiveVisionBus(privacy_blinder=_BlockedBlinder())  # type: ignore[arg-type]
    bus._dxcam_cam = camera
    bus._backend_name = "dxcam_dxgi"

    packet = bus.capture_once()

    assert packet.redacted is True
    assert packet.redacted_reason == "sensitive_window"
    assert np.count_nonzero(packet.frame) == 0
    assert bus.latest() is packet

    bus.stop()
    assert camera.stopped is True
    assert bus.latest() is None
    assert bus._dxcam_cam is None

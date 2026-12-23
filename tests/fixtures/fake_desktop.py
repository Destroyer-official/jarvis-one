"""Offline Simulated Desktop CI Test Driver (`--fake` mode, Phase J).

Provides mock windows, UIA control trees, synthetic dirty-rect frames, and a
deterministic scripted planner so all 4 modes (`dry_run`, `background`, `drive`,
`guide`), the 6-clock profiler, stateful `"again"` commands, and MCP desktop
tools run cleanly on headless Linux CI without a physical monitor or GPU.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator, Optional

import numpy as np

from jarvis_one.desktop.live_vision_bus import LiveVisionBus
from jarvis_one.desktop.privacy_guard import PrivacyBlinder
from jarvis_one.desktop.screen_overlay import ScreenOverlay
from jarvis_one.desktop.six_clocks import SixClockProfiler
from jarvis_one.desktop.stream_executor import HyperdriveStreamExecutor
from jarvis_one.desktop.uia_delta import UIAControl, UIADeltaTracker, UIASnapshot
from jarvis_one.desktop.win32_actuation import HumanInterruptHook, Win32Actuator


class FakeDesktopHarness:
    """Self-contained headless desktop harness for CI and offline verification."""

    def __init__(
        self,
        *,
        mode: str = "background",
        only_app: str = "",
        clocks_path: Optional[Path] = None,
    ) -> None:
        self.sent_inputs: list[Any] = []
        self.active_window = ("notepad.exe", "notes.txt - Notepad")
        self.controls: list[UIAControl] = [
            UIAControl("Edit:Editor:", "Edit", "Text Editor", value="hello", rect_px=(100, 120, 900, 600), center_norm=(0.26, 0.33)),
            UIAControl("Button:Save:", "Button", "Save", rect_px=(120, 60, 200, 96), center_norm=(0.08, 0.07)),
            UIAControl("Button:Scientific:", "Button", "Scientific", rect_px=(220, 60, 320, 96), center_norm=(0.14, 0.07)),
        ]
        self.frame_seq = 0
        self.hook = HumanInterruptHook()
        self.overlay = ScreenOverlay()
        self.privacy = PrivacyBlinder(only_app=only_app)
        self.uia = UIADeltaTracker(privacy_blinder=self.privacy)
        self.uia.snapshot_foreground = self._fake_snapshot  # type: ignore[method-assign]
        self.uia.invoke = self._fake_invoke  # type: ignore[method-assign]
        self.uia.set_value = self._fake_set_value  # type: ignore[method-assign]

        self.vision_bus = LiveVisionBus(privacy_blinder=self.privacy, capture_fn=self._fake_frame)
        self.actuator = Win32Actuator(
            interrupt_hook=self.hook,
            send_input_fn=lambda batch: (self.sent_inputs.extend(batch), len(batch))[1],
            cursor_pos_fn=lambda: (200, 200),
            bounds_fn=lambda: (0, 0, 1920, 1080),
            glide_default_ms=0,
        )
        self.profiler = SixClockProfiler(path=clocks_path) if clocks_path else None
        self.executor = HyperdriveStreamExecutor(
            actuator=self.actuator,
            interrupt_hook=self.hook,
            uia=self.uia,
            vision_bus=self.vision_bus,
            overlay=self.overlay,
            privacy_blinder=self.privacy,
            mode=mode,
            only_app=only_app,
            clock_profiler=self.profiler,
            stream_fn=self._default_scripted_stream,
            require_post_action_observation=False,
        )

    def _fake_frame(self) -> np.ndarray:
        self.frame_seq += 1
        img = np.zeros((360, 640, 3), dtype=np.uint8)
        x = (self.frame_seq * 17) % 500
        img[80:140, x : x + 60] = (40, 200, 160)
        return img

    def _fake_snapshot(self, *, hwnd: Any = None, app: str = "", raise_window: bool = False, **kw: Any) -> UIASnapshot:
        proc, title = self.active_window
        if app:
            proc = app if app.endswith(".exe") else f"{app}.exe"
            title = f"{app} window"
        dec = self.privacy.check_window(title, proc)
        if dec.blocked:
            return UIASnapshot(hwnd=1, title="", process_name=proc, blocked=True, skipped_reason=dec.reason, latency_ms=0.2, backend="fake")
        return UIASnapshot(hwnd=1, title=title, process_name=proc, controls=list(self.controls), latency_ms=0.4, backend="fake")

    def _fake_invoke(self, **kw: Any) -> dict[str, Any]:
        return {"ok": True, "pattern": "InvokePattern", "cursor_moved": False, "fake": True, "latency_ms": 0.3}

    def _fake_set_value(self, text: str, **kw: Any) -> dict[str, Any]:
        return {"ok": True, "pattern": "ValuePattern", "cursor_moved": False, "chars": len(str(text)), "fake": True, "latency_ms": 0.3}

    def _default_scripted_stream(self, _msgs: list[dict[str, str]], _model: str) -> tuple[Iterator[str], dict[str, int]]:
        if "Recent executed:" in _msgs[1]["content"]:
            return iter(['{"op":"done","result":"fake_complete"}\n']), {"cache_n": 180, "prompt_n": 20}
        lines = [
            '{"op":"scroll","dy":-4}\n',
            '{"op":"ui_invoke","name":"Save"}\n',
        ]
        return iter(lines), {"cache_n": 180, "prompt_n": 20}

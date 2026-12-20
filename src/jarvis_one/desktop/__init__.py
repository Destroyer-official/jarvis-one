"""JARVIS ONE Hyperdrive — OS-native Windows 11 desktop control engine.

Modules:
  - win32_actuation: PER_MONITOR_AWARE_V2 DPI, SendInput actuation, <1 ms LL human interrupt hook
  - screen_overlay: Topmost click-through Win32 highlight box & status pill overlay
  - uia_delta: Foreground-only UIA snapshots, silent Invoke/Value/Toggle patterns, compact diffs
  - live_vision_bus: Adaptive DXGI/MSS/GDI dirty-rect bus + Privacy Blinder & Ring-3 guard
  - stream_executor: Hybrid GUI-API priority + SSE NDJSON action-block streaming executor
  - preact_fsm: PreAct compiled state machines, VisualSkill crop matching & GUI-HARVEST
"""

from __future__ import annotations

__all__ = [
    "win32_actuation",
    "screen_overlay",
    "privacy_guard",
    "uia_delta",
    "live_vision_bus",
    "stream_executor",
    "preact_fsm",
]

"""Stateful <1 ms relative desktop command grammar (Phase J).

Deterministic Layer 0 desktop commands (zero LLM calls):
  * scroll up/down [N]
  * next tab / prev tab / previous tab
  * zoom in / zoom out / reset zoom
  * press <key or hotkey chord>
  * open <app>
  * Stateful relative follow-ups: "again", "more", "a little more", "back"
    reusing the last verified non-destructive action (never repeats delete/confirm!).

Every matched action is still routed through the executor's safety gate & active mode.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any, Optional

_SCROLL_RE = re.compile(r"^(?:scroll\s+)?(up|down)(?:\s+(\d+))?$", re.IGNORECASE)
_TAB_NEXT_RE = re.compile(r"^(?:next|switch)\s+tab$", re.IGNORECASE)
_TAB_PREV_RE = re.compile(r"^(?:prev|previous)\s+tab$", re.IGNORECASE)
_ZOOM_IN_RE = re.compile(r"^zoom\s+in$", re.IGNORECASE)
_ZOOM_OUT_RE = re.compile(r"^zoom\s+out$", re.IGNORECASE)
_ZOOM_RESET_RE = re.compile(r"^(?:reset\s+zoom|zoom\s+reset)$", re.IGNORECASE)
_PRESS_RE = re.compile(r"^press\s+([a-z0-9_+ -]+)$", re.IGNORECASE)
_OPEN_RE = re.compile(r"^open\s+(.+)$", re.IGNORECASE)
_OVERLAY_CLEAR_RE = re.compile(
    r"^(?:clear|erase|remove|dismiss)\s+(?:(?:all|the)\s+)?"
    r"(?:overlay(?:\s+(?:annotations?|notes?|ink))?|annotations?|"
    r"screen\s+annotations?|on-screen\s+annotations?|ink\s+marks?)$",
    re.IGNORECASE,
)

_REPEAT_WORDS = frozenset({"again", "repeat", "more", "do it again", "same again"})
_LITTLE_MORE_WORDS = frozenset({"a little more", "little more", "slightly more", "bit more"})
_BACK_WORDS = frozenset({"back", "go back", "undo that", "reverse"})

_NON_REPEATABLE_OPS = frozenset({"confirm", "done", "delete"})


@dataclass
class GrammarMatch:
    matched: bool
    action: Optional[dict[str, Any]] = None
    source: str = "instant_grammar"
    relative: bool = False
    latency_ms: float = 0.0


def _invert_action(act: dict[str, Any]) -> Optional[dict[str, Any]]:
    op = str(act.get("op") or "").lower()
    if op == "scroll":
        return {"op": "scroll", "dy": -int(act.get("dy", -3)), "dx": -int(act.get("dx", 0))}
    if op == "desktop_left":
        return {"op": "desktop_right"}
    if op == "desktop_right":
        return {"op": "desktop_left"}
    if op == "hotkey":
        keys = [str(k).lower() for k in (act.get("keys") or [])]
        if keys == ["ctrl", "tab"]:
            return {"op": "hotkey", "keys": ["ctrl", "shift", "tab"]}
        if keys == ["ctrl", "shift", "tab"]:
            return {"op": "hotkey", "keys": ["ctrl", "tab"]}
        if keys == ["ctrl", "plus"] or keys == ["ctrl", "equal"]:
            return {"op": "hotkey", "keys": ["ctrl", "minus"]}
        if keys == ["ctrl", "minus"]:
            return {"op": "hotkey", "keys": ["ctrl", "plus"]}
        return {"op": "hotkey", "keys": ["ctrl", "z"]}
    return {"op": "hotkey", "keys": ["alt", "left"]}


def _scale_action(act: dict[str, Any], factor: float) -> dict[str, Any]:
    out = dict(act)
    if out.get("op") == "scroll":
        dy = int(out.get("dy", -3))
        scaled = int(round(dy * factor))
        if scaled == 0:
            scaled = -1 if dy < 0 else 1
        out["dy"] = scaled
    return out


class InstantDesktopGrammar:
    """Zero-LLM <1 ms deterministic desktop command matcher with stateful repeat/back."""

    def __init__(self) -> None:
        self._last_action: Optional[dict[str, Any]] = None

    @property
    def last_action(self) -> Optional[dict[str, Any]]:
        return dict(self._last_action) if self._last_action is not None else None

    def record_verified(self, action: dict[str, Any]) -> None:
        """Record a verified non-destructive action for future 'again'/'more'/'back' commands."""
        op = str(action.get("op") or "").lower()
        if op in _NON_REPEATABLE_OPS:
            return
        if op == "hotkey":
            low = {str(k).lower() for k in (action.get("keys") or [])}
            if "delete" in low or "del" in low:
                return
        self._last_action = dict(action)

    def match(self, text: str) -> GrammarMatch:
        t0 = time.perf_counter()
        raw = str(text or "").strip()
        if not raw:
            return GrammarMatch(matched=False, latency_ms=(time.perf_counter() - t0) * 1000.0)
        low = raw.lower().rstrip(".!?")

        # Stateful relative follow-ups
        if low in _REPEAT_WORDS and self._last_action is not None:
            return GrammarMatch(True, dict(self._last_action), "instant_grammar:repeat", True, (time.perf_counter() - t0) * 1000.0)
        if low in _LITTLE_MORE_WORDS and self._last_action is not None:
            return GrammarMatch(True, _scale_action(self._last_action, 0.5), "instant_grammar:little_more", True, (time.perf_counter() - t0) * 1000.0)
        if low in _BACK_WORDS and self._last_action is not None:
            inv = _invert_action(self._last_action)
            if inv is not None:
                return GrammarMatch(True, inv, "instant_grammar:back", True, (time.perf_counter() - t0) * 1000.0)

        m = _SCROLL_RE.match(low)
        if m:
            direction = m.group(1).lower()
            mag = int(m.group(2) or 4)
            dy = mag if direction == "up" else -mag
            act = {"op": "scroll", "dy": dy, "dx": 0}
            return GrammarMatch(True, act, "instant_grammar:scroll", False, (time.perf_counter() - t0) * 1000.0)

        if _TAB_NEXT_RE.match(low):
            return GrammarMatch(True, {"op": "hotkey", "keys": ["ctrl", "tab"]}, "instant_grammar:tab", False, (time.perf_counter() - t0) * 1000.0)
        if _TAB_PREV_RE.match(low):
            return GrammarMatch(True, {"op": "hotkey", "keys": ["ctrl", "shift", "tab"]}, "instant_grammar:tab", False, (time.perf_counter() - t0) * 1000.0)
        if _ZOOM_IN_RE.match(low):
            return GrammarMatch(True, {"op": "hotkey", "keys": ["ctrl", "plus"]}, "instant_grammar:zoom", False, (time.perf_counter() - t0) * 1000.0)
        if _ZOOM_OUT_RE.match(low):
            return GrammarMatch(True, {"op": "hotkey", "keys": ["ctrl", "minus"]}, "instant_grammar:zoom", False, (time.perf_counter() - t0) * 1000.0)
        if _ZOOM_RESET_RE.match(low):
            return GrammarMatch(True, {"op": "hotkey", "keys": ["ctrl", "0"]}, "instant_grammar:zoom", False, (time.perf_counter() - t0) * 1000.0)
        if _OVERLAY_CLEAR_RE.match(low):
            return GrammarMatch(True, {"op": "ink_clear"}, "instant_grammar:overlay_clear", False, (time.perf_counter() - t0) * 1000.0)

        mp = _PRESS_RE.match(low)
        if mp:
            combo = mp.group(1).strip()
            parts = [p.strip() for p in combo.replace("-", "+").split("+") if p.strip()]
            if len(parts) == 1:
                act = {"op": "press", "key": parts[0]}
            else:
                act = {"op": "hotkey", "keys": parts}
            return GrammarMatch(True, act, "instant_grammar:press", False, (time.perf_counter() - t0) * 1000.0)

        mo = _OPEN_RE.match(raw)
        if mo:
            target = mo.group(1).strip()
            if (
                target
                and len(target.split()) <= 4
                and not re.search(r"[,;]", target)
                and not re.search(
                    r"\b(?:and|then|type|write|click|press|compute|calculate|search|find|send)\b",
                    target,
                    re.IGNORECASE,
                )
            ):
                return GrammarMatch(True, {"op": "launch", "app": target}, "instant_grammar:open", False, (time.perf_counter() - t0) * 1000.0)

        return GrammarMatch(matched=False, latency_ms=(time.perf_counter() - t0) * 1000.0)

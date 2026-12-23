"""Dedicated Fast Binary Micro-Decider (Phase J).

Offloads 4 bounded yes/no questions from `Qwen3.5-4B` (`gguf-brain`/`gguf-local`):
  1. `is_step_done`
  2. `is_plan_stale`
  3. `is_action_risky`
  4. `is_speech_for_me`

Resolves deterministically in `<5 ms` first; falls back ONLY to `gguf-fast`
(`MiniCPM5-1B`, tight `max_tokens=16` structured JSON) when ambiguous.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

import httpx

from jarvis_one.platform.warm_workers import check_delete_guard

DEFAULT_LLAMA_SWAP_URL = "http://127.0.0.1:8080/v1/chat/completions"
FAST_DECIDER_MODEL = "gguf-fast"

_EXTERNAL_OPS = frozenset({"whatsapp_send", "email_send", "web_form_submit", "payment_checkout", "git_push"})
_WAKE_PREFIXES = ("jarvis", "hey jarvis", "ok jarvis", "computer")


@dataclass(frozen=True)
class MicroDecision:
    question: str
    answer: bool
    confidence: float
    source: str  # deterministic | gguf-fast
    latency_ms: float


class MicroDecider:
    """Fast `<5 ms` deterministic + `gguf-fast` (`max_tokens=16`) binary decision helper."""

    def __init__(
        self,
        *,
        endpoint: str = DEFAULT_LLAMA_SWAP_URL,
        model: str = FAST_DECIDER_MODEL,
        llm_fn: Optional[Callable[[str], str]] = None,
    ) -> None:
        self.endpoint = endpoint
        self.model = model
        self._llm_fn = llm_fn

    def _ask_fast_llm(self, question: str, context: dict[str, Any]) -> bool:
        prompt = f"Question: {question}\nContext: {json.dumps(context, default=str)[:300]}\nReply ONLY JSON: {{\"answer\": true}}"
        try:
            if self._llm_fn is not None:
                raw = self._llm_fn(prompt)
            else:
                payload = {
                    "model": self.model,
                    "temperature": 0.0,
                    "max_tokens": 16,
                    "chat_template_kwargs": {"enable_thinking": False},
                    "messages": [{"role": "user", "content": prompt}],
                }
                with httpx.Client(timeout=8.0) as client:
                    resp = client.post(self.endpoint, json=payload)
                    resp.raise_for_status()
                    raw = str(resp.json()["choices"][0]["message"]["content"] or "")
        except Exception:  # noqa: BLE001
            # A dropped local backend must degrade to an honest false decision,
            # never crash desktop Phase J control or wake the large brain.
            return False
        m = re.search(r"\{[^}]*\}", raw)
        if m:
            try:
                return bool(json.loads(m.group(0)).get("answer"))
            except Exception:  # noqa: BLE001
                pass
        return "true" in raw.lower() or "yes" in raw.lower()

    def is_step_done(
        self,
        *,
        action_ok: Optional[bool] = None,
        ui_changed: Optional[bool] = None,
        expected_text: str = "",
        observed_text: str = "",
        allow_llm: bool = True,
    ) -> MicroDecision:
        t0 = time.perf_counter()
        if action_ok is False:
            return MicroDecision("is_step_done", False, 1.0, "deterministic", (time.perf_counter() - t0) * 1000.0)
        if expected_text and observed_text:
            hit = expected_text.lower() in observed_text.lower()
            return MicroDecision("is_step_done", hit, 0.95, "deterministic", (time.perf_counter() - t0) * 1000.0)
        if action_ok is True and ui_changed is True:
            return MicroDecision("is_step_done", True, 0.92, "deterministic", (time.perf_counter() - t0) * 1000.0)
        if not allow_llm:
            return MicroDecision("is_step_done", bool(action_ok), 0.5, "deterministic", (time.perf_counter() - t0) * 1000.0)
        ans = self._ask_fast_llm("is_step_done", {"action_ok": action_ok, "ui_changed": ui_changed, "obs": observed_text[:120]})
        return MicroDecision("is_step_done", ans, 0.75, "gguf-fast", (time.perf_counter() - t0) * 1000.0)

    def is_plan_stale(
        self,
        *,
        hwnd_changed: bool = False,
        drift_px: float = 0.0,
        busy_frames: int = 0,
        max_drift_px: float = 12.0,
        allow_llm: bool = False,
    ) -> MicroDecision:
        t0 = time.perf_counter()
        if hwnd_changed or drift_px > max_drift_px or busy_frames > 2:
            return MicroDecision("is_plan_stale", True, 1.0, "deterministic", (time.perf_counter() - t0) * 1000.0)
        if not allow_llm or (drift_px <= max_drift_px * 0.5 and busy_frames <= 1):
            return MicroDecision("is_plan_stale", False, 0.95, "deterministic", (time.perf_counter() - t0) * 1000.0)
        ans = self._ask_fast_llm("is_plan_stale", {"drift_px": drift_px, "busy_frames": busy_frames})
        return MicroDecision("is_plan_stale", ans, 0.75, "gguf-fast", (time.perf_counter() - t0) * 1000.0)

    def is_action_risky(self, action: dict[str, Any], *, allow_llm: bool = False) -> MicroDecision:
        t0 = time.perf_counter()
        op = str(action.get("op") or "").lower()
        if op in ("confirm",) or op in _EXTERNAL_OPS or str(action.get("effect_class") or "").lower() in _EXTERNAL_OPS:
            return MicroDecision("is_action_risky", True, 1.0, "deterministic", (time.perf_counter() - t0) * 1000.0)
        if op == "hotkey":
            low = {str(k).lower() for k in (action.get("keys") or [])}
            if "shift" in low and ("delete" in low or "del" in low):
                return MicroDecision("is_action_risky", True, 1.0, "deterministic", (time.perf_counter() - t0) * 1000.0)
        for key in ("command", "cmd", "script", "code"):
            val = action.get(key)
            if val:
                g = check_delete_guard(str(val), kind="python" if key in ("script", "code") else "shell")
                if g.get("blocked") or g.get("delete_detected"):
                    return MicroDecision("is_action_risky", True, 1.0, "deterministic", (time.perf_counter() - t0) * 1000.0)
        if op in ("launch", "focus", "move", "scroll", "ink_box", "ink_circle", "ink_arrow", "ink_note", "ink_clear", "guide_only", "wait_change", "done"):
            return MicroDecision("is_action_risky", False, 0.99, "deterministic", (time.perf_counter() - t0) * 1000.0)
        if not allow_llm:
            return MicroDecision("is_action_risky", False, 0.85, "deterministic", (time.perf_counter() - t0) * 1000.0)
        ans = self._ask_fast_llm("is_action_risky", {"action": action})
        return MicroDecision("is_action_risky", ans, 0.75, "gguf-fast", (time.perf_counter() - t0) * 1000.0)

    def is_speech_for_me(
        self,
        transcript: str,
        *,
        session_active: bool = False,
        allow_llm: bool = True,
    ) -> MicroDecision:
        t0 = time.perf_counter()
        low = str(transcript or "").strip().lower()
        if not low:
            return MicroDecision("is_speech_for_me", False, 1.0, "deterministic", (time.perf_counter() - t0) * 1000.0)
        if any(low.startswith(w) for w in _WAKE_PREFIXES):
            return MicroDecision("is_speech_for_me", True, 0.99, "deterministic", (time.perf_counter() - t0) * 1000.0)
        if session_active and len(low.split()) >= 1:
            return MicroDecision("is_speech_for_me", True, 0.85, "deterministic", (time.perf_counter() - t0) * 1000.0)
        if not allow_llm:
            return MicroDecision("is_speech_for_me", False, 0.6, "deterministic", (time.perf_counter() - t0) * 1000.0)
        ans = self._ask_fast_llm("is_speech_for_me", {"transcript": low[:160], "session_active": session_active})
        return MicroDecision("is_speech_for_me", ans, 0.72, "gguf-fast", (time.perf_counter() - t0) * 1000.0)

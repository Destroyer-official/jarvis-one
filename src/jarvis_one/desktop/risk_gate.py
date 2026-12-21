"""Pre-Action Risk Gate & 3-Second Cancellable Countdown (Phase I).

Policy:
  * 0 approval popups for normal local actions.
  * Hard `[y/N]` + `send2trash` strictly for file/folder deletions.
  * For high-consequence external side-effects ONLY (`whatsapp_send`, `email_send`,
    `web_form_submit`, `payment_checkout`, `git_push`), run a fast Ring-0 goal
    alignment check and emit a 3-second cancellable countdown
    (`"Sending to <target> in 3s — [Cancel / Esc]"`), proceeding automatically
    unless cancelled.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

EXTERNAL_EFFECT_CLASSES = frozenset(
    {
        "whatsapp_send",
        "send_message",
        "email_send",
        "web_form_submit",
        "payment_checkout",
        "git_push",
    }
)


@dataclass(frozen=True)
class RiskDecision:
    requires_countdown: bool
    countdown_s: float = 0.0
    effect_class: str = "local"
    target: str = ""
    goal_aligned: bool = True
    warning: str = ""
    prompt: str = ""


def assess_pre_action_risk(
    *,
    effect_class: str,
    target: str = "",
    ring0_goal: str = "",
    countdown_s: float = 3.0,
) -> RiskDecision:
    eff = str(effect_class or "local").strip().lower()
    if eff not in EXTERNAL_EFFECT_CLASSES:
        return RiskDecision(requires_countdown=False, effect_class=eff, target=target)

    tgt = str(target or "").strip()
    goal_low = str(ring0_goal or "").lower()
    tgt_low = tgt.lower()
    aligned = True
    warn = ""
    if tgt_low and goal_low and tgt_low not in goal_low:
        # Check token overlap for recipient/domain alignment
        tgt_toks = [w for w in tgt_low.replace("@", " ").replace(".", " ").split() if len(w) >= 3]
        if tgt_toks and not any(w in goal_low for w in tgt_toks):
            aligned = False
            warn = f"Target '{tgt}' not clearly named in original goal"

    prompt = f"Sending to {tgt or eff} in {int(round(countdown_s))}s — [Cancel / Esc]"
    if warn:
        prompt = f"WARNING ({warn}) · {prompt}"
    return RiskDecision(
        requires_countdown=True,
        countdown_s=float(countdown_s),
        effect_class=eff,
        target=tgt,
        goal_aligned=aligned,
        warning=warn,
        prompt=prompt,
    )


def run_cancellable_countdown(
    decision: RiskDecision,
    *,
    cancel_event: Optional[threading.Event] = None,
    on_tick: Optional[Callable[[int, str], None]] = None,
) -> dict[str, Any]:
    """Wait up to `decision.countdown_s`, proceeding automatically unless cancelled."""
    if not decision.requires_countdown or decision.countdown_s <= 0:
        return {"proceed": True, "cancelled": False, "waited_s": 0.0}
    ev = cancel_event or threading.Event()
    t0 = time.monotonic()
    remaining = decision.countdown_s
    last_whole = -1
    while remaining > 0:
        whole = int(remaining + 0.999)
        if whole != last_whole and on_tick is not None:
            on_tick(whole, decision.prompt)
            last_whole = whole
        if ev.wait(timeout=min(0.1, remaining)):
            return {"proceed": False, "cancelled": True, "waited_s": round(time.monotonic() - t0, 3)}
        remaining = decision.countdown_s - (time.monotonic() - t0)
    return {"proceed": True, "cancelled": False, "waited_s": round(time.monotonic() - t0, 3)}

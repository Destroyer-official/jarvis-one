"""AgentHeal Access-Barrier Detector & Goal-Preserving Recovery (Phase H).

Deterministically detects 5 common web/desktop barriers:
  (a) CAPTCHA / Cloudflare challenge
  (b) Login / 2FA wall
  (c) HTTP 401 / 403 / 429 / 451 block
  (d) Paywall / broken 404 resource
  (e) Suspicious look-alike domain mismatch vs. requested legitimate domain

Hard policy: caps automatic retries on any barrier at `max_retries=2`, then either
pivots to a legitimate alternative source OR escalates cleanly into
`PAUSED_INPUT_REQUIRED` with a user-facing prompt (never infinite retry loops!).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Sequence
from urllib.parse import urlparse

_CAPTCHA_RE = re.compile(
    r"(?i)(?:recaptcha|hcaptcha|cloudflare\s+turnstile|cf-challenge|verify\s+you\s+are\s+human|"
    r"checking\s+your\s+browser\s+before\s+accessing|attention\s+required!\s*\|\s*cloudflare)"
)
_LOGIN_RE = re.compile(
    r"(?i)(?:sign\s+in\s+to\s+continue|log\s+in\s+required|two-factor\s+authentication|"
    r"enter\s+(?:your\s+)?(?:verification|2fa|mfa|otp)\s+code|authentication\s+required|"
    r"<input\b[^>]*\btype\s*=\s*[\"']?\s*password\s*[\"']?[^>]*>|"
    r"<input\b[^>]*\bname\s*=\s*[\"']?\s*password\s*[\"']?[^>]*>)"
)
_PAYWALL_RE = re.compile(
    r"(?i)(?:subscribe\s+to\s+continue\s+reading|members-only\s+story|paywall|create\s+a\s+free\s+account\s+to\s+read)"
)

BLOCKED_HTTP_STATUSES = frozenset({401, 403, 429, 451})


def _levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        curr = [i]
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            curr.append(min(curr[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def _host_of(url_or_host: str) -> str:
    raw = str(url_or_host or "").strip().lower()
    if "://" in raw:
        raw = urlparse(raw).hostname or ""
    return raw.removeprefix("www.").strip(".")


@dataclass(frozen=True)
class BarrierDetection:
    detected: bool
    barrier_type: str = ""  # captcha_challenge | login_wall | http_block | broken_or_paywall | lookalike_domain
    detail: str = ""
    requires_human: bool = False
    http_status: Optional[int] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "detected": self.detected,
            "barrier_type": self.barrier_type,
            "detail": self.detail,
            "requires_human": self.requires_human,
            "http_status": self.http_status,
        }


def detect_barrier(
    *,
    content: str = "",
    http_status: Optional[int] = None,
    requested_domain: str = "",
    actual_url: str = "",
) -> BarrierDetection:
    """Deterministically detect any of the 5 web/desktop access barriers."""
    # (e) Look-alike / typosquat domain check
    if requested_domain and actual_url:
        want = _host_of(requested_domain)
        got = _host_of(actual_url)
        if want and got and got != want and not got.endswith(f".{want}"):
            # Check homograph/typosquat or hyphenated impersonation
            dist = _levenshtein(want, got)
            if dist <= 2 or (want.split(".")[0] in got and got != want):
                return BarrierDetection(
                    detected=True,
                    barrier_type="lookalike_domain",
                    detail=f"Suspicious domain mismatch: requested '{want}', got '{got}' (edit_dist={dist})",
                    requires_human=True,
                    http_status=http_status,
                )

    # (a) CAPTCHA / Cloudflare challenge
    if content and _CAPTCHA_RE.search(content):
        return BarrierDetection(
            detected=True,
            barrier_type="captcha_challenge",
            detail="CAPTCHA / anti-bot verification challenge detected",
            requires_human=True,
            http_status=http_status,
        )

    # (c) HTTP 401/403/429/451 block
    if http_status in BLOCKED_HTTP_STATUSES:
        return BarrierDetection(
            detected=True,
            barrier_type="http_block",
            detail=f"HTTP {http_status} access barrier",
            requires_human=(http_status in (401, 403)),
            http_status=http_status,
        )

    # (b) Login / 2FA wall
    if content and _LOGIN_RE.search(content):
        return BarrierDetection(
            detected=True,
            barrier_type="login_wall",
            detail="Login / 2FA authentication wall detected",
            requires_human=True,
            http_status=http_status,
        )

    # (d) Paywall / broken 404 resource
    if http_status == 404:
        return BarrierDetection(
            detected=True,
            barrier_type="broken_or_paywall",
            detail="HTTP 404 resource not found",
            requires_human=False,
            http_status=http_status,
        )
    if content and _PAYWALL_RE.search(content):
        return BarrierDetection(
            detected=True,
            barrier_type="broken_or_paywall",
            detail="Paywall detected",
            requires_human=False,
            http_status=http_status,
        )

    return BarrierDetection(detected=False, http_status=http_status)


@dataclass
class RecoveryOutcome:
    action: str  # proceed | retry | pivot | pause_input_required
    attempts: int
    control_state: str
    barrier: BarrierDetection
    pivot_source: str = ""
    pivot_data: Any = None
    user_prompt: str = ""
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "attempts": self.attempts,
            "control_state": self.control_state,
            "barrier": self.barrier.to_dict(),
            "pivot_source": self.pivot_source,
            "user_prompt": self.user_prompt,
            "notes": list(self.notes),
        }


class BarrierRecoveryController:
    """Enforces <=2 retries per barrier key, then pivots or pauses in PAUSED_INPUT_REQUIRED."""

    def __init__(self, *, max_retries: int = 2) -> None:
        self.max_retries = max(1, min(2, int(max_retries)))
        self._attempts: dict[str, int] = {}

    def reset(self, key: Optional[str] = None) -> None:
        if key is None:
            self._attempts.clear()
        else:
            self._attempts.pop(key, None)

    def handle(
        self,
        barrier_key: str,
        barrier: BarrierDetection,
        *,
        alt_sources: Sequence[str] = (),
        pivot_fn: Optional[Callable[[str], Optional[Any]]] = None,
    ) -> RecoveryOutcome:
        if not barrier.detected:
            return RecoveryOutcome(action="proceed", attempts=0, control_state="RUNNING", barrier=barrier)

        cnt = self._attempts.get(barrier_key, 0) + 1
        self._attempts[barrier_key] = cnt

        # Allow at most max_retries (<= 2) automatic attempts before pivot or clean human escalation
        if cnt < self.max_retries and barrier.barrier_type not in ("captcha_challenge", "login_wall", "lookalike_domain"):
            return RecoveryOutcome(
                action="retry",
                attempts=cnt,
                control_state="RUNNING",
                barrier=barrier,
                notes=[f"retry {cnt}/{self.max_retries} for {barrier.barrier_type}"],
            )

        # Hard cap reached or human-gated barrier -> try legitimate pivot source first (except lookalike security stop)
        if barrier.barrier_type != "lookalike_domain" and pivot_fn is not None and alt_sources:
            for src in alt_sources:
                alt_data = pivot_fn(src)
                if alt_data is not None:
                    return RecoveryOutcome(
                        action="pivot",
                        attempts=cnt,
                        control_state="RUNNING",
                        barrier=barrier,
                        pivot_source=src,
                        pivot_data=alt_data,
                        notes=[f"pivoted from {barrier.barrier_type} to {src}"],
                    )

        # Escalate cleanly to PAUSED_INPUT_REQUIRED (never loop endlessly!)
        if barrier.barrier_type == "lookalike_domain":
            prompt = f"Security halt: {barrier.detail}. Verify URL before continuing."
        elif barrier.barrier_type == "captcha_challenge":
            prompt = "CAPTCHA needed — solve it and click Resume"
        elif barrier.barrier_type == "login_wall":
            prompt = "Login/2FA needed — complete authentication, then click Resume"
        else:
            prompt = "Login/CAPTCHA needed — solve it and click Resume"

        return RecoveryOutcome(
            action="pause_input_required",
            attempts=cnt,
            control_state="PAUSED_INPUT_REQUIRED",
            barrier=barrier,
            user_prompt=prompt,
            notes=[f"escalated after {cnt} attempt(s) (cap={self.max_retries})"],
        )

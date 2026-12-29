"""Warm Persistent Browser Daemon, Profile Split, Patchright Stealth & JIT Human Handoff.

JARVIS v3.2 BrowserOS Engine — Section 1:
* Managed persistent Chromium/Chrome daemon across turns with configurable idle
  auto-shutdown (``ttl=180s``) and ``PID + process_create_time`` lockfile
  (``data/runtime/browser_daemon.lock``) so cleanup NEVER kills an unrelated
  reused PID and guarantees 0 orphan browser processes.
* Two security-isolated profiles:
  - ``research`` (default): clean ephemeral/sandboxed context with zero personal
    cookies; optionally aborts heavy non-essential ad/tracker/font requests.
  - ``personal`` (opt-in): dedicated persistent local profile under
    ``data/browser_profiles/personal`` or explicit ``cdp_url`` attach.
* Optional ``patchright`` stealth driver (``channel="chrome"``, no
  ``--enable-automation`` / ``Runtime.enable`` leaks) with transparent fallback
  to standard Playwright.
* JIT Human Handoff (``browser_handoff``) with live HUD SSE event
  (``browser_handoff_required``) and seamless resume via
  ``POST /api/browser/handoff/resume/{session_id}``.
"""

from __future__ import annotations

import asyncio
import importlib.metadata
import importlib.util
import json
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

from jarvis_one.desktop.browser_profiles import sanitize_profile_name, validate_cdp_endpoint
from jarvis_one.platform.paths import DATA_DIR

logger = logging.getLogger(__name__)

DEFAULT_DAEMON_TTL_SECONDS = 180.0
DEFAULT_LOCKFILE_PATH = DATA_DIR / "runtime" / "browser_daemon.lock"
PERSONAL_PROFILE_DIR = DATA_DIR / "browser_profiles" / "personal"
BROWSER_PROFILES = ("research", "personal")

_AD_TRACKER_DOMAINS = (
    "doubleclick.net",
    "googlesyndication.com",
    "google-analytics.com",
    "googletagmanager.com",
    "facebook.net",
    "connect.facebook.net",
    "ads-twitter.com",
    "analytics.tiktok.com",
    "hotjar.com",
    "segment.io",
    "mixpanel.com",
    "sentry.io",
    "scorecardresearch.com",
    "quantserve.com",
)
_HEAVY_RESOURCE_TYPES = frozenset({"font", "media"})

_HANDOFF_GATE_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "cloudflare_turnstile",
        "Cloudflare challenge or Turnstile verification detected",
        re.compile(
            r"(?:cf-turnstile|challenges\.cloudflare\.com|challenge-platform|"
            r"attention required!\s*\|\s*cloudflare|ddos protection by cloudflare|"
            r"checking your browser before accessing|just a moment\.\.\.)",
            re.IGNORECASE,
        ),
    ),
    (
        "recaptcha",
        "reCAPTCHA verification detected",
        re.compile(r"(?:g-recaptcha|recaptcha|i['’]?m not a robot|i am not a robot)", re.IGNORECASE),
    ),
    (
        "hcaptcha",
        "hCaptcha verification detected",
        re.compile(r"(?:h-captcha|hcaptcha|complete the captcha)", re.IGNORECASE),
    ),
    (
        "captcha",
        "CAPTCHA or human verification challenge detected",
        re.compile(
            r"(?:verify you are human|human verification|security challenge|"
            r"security check required|solve the captcha|enter the captcha)",
            re.IGNORECASE,
        ),
    ),
    (
        "2fa_otp",
        "Two-factor authentication / OTP verification detected",
        re.compile(
            r"(?:two-factor authentication|two-step verification|2-step verification|"
            r"\b2fa\b.*(?:code|verify|verification|authenticate)|"
            r"enter (?:your |the )?(?:verification|security|one-time|6-digit|otp) code|"
            r"one-time password|one-time passcode|authenticator app|"
            r"verify your identity with (?:a code|your phone|an authenticator))",
            re.IGNORECASE,
        ),
    ),
    (
        "login_wall",
        "Login / authentication wall detected",
        re.compile(
            r"(?:sign in to continue|log in to continue|login required|"
            r"please sign in to your account|enter your password to continue|"
            r"session expired.*(?:sign in|log in))",
            re.IGNORECASE,
        ),
    ),
    (
        "payment_checkout",
        "Payment / checkout screen detected",
        re.compile(
            r"(?:card number.*(?:expiration|expiry|cvv|cvc)|"
            r"(?:billing address|payment method).*(?:place order|complete purchase|pay now)|"
            r"confirm (?:your )?(?:purchase|payment|order)\s+(?:total|amount))",
            re.IGNORECASE | re.DOTALL,
        ),
    ),
)


def detect_patchright() -> dict[str, Any]:
    """Return whether ``patchright`` is installed and its version."""
    spec = importlib.util.find_spec("patchright")
    if spec is None:
        return {"available": False, "version": None}
    try:
        ver = importlib.metadata.version("patchright")
    except Exception:  # noqa: BLE001
        ver = "unknown"
    return {"available": True, "version": ver}


def get_async_playwright(*, stealth: bool = True) -> tuple[Any, str]:
    """Return ``(async_playwright_callable, driver_name)`` with transparent fallback.

    Prefers ``patchright.async_api.async_playwright`` when ``stealth=True`` and
    installed, falling back seamlessly to ``playwright.async_api.async_playwright``.
    """
    import sys

    pw_mod = sys.modules.get("playwright.async_api")
    if pw_mod is not None and getattr(pw_mod, "__file__", None) is None:
        return pw_mod.async_playwright, "playwright"
    if stealth:
        try:
            from patchright.async_api import async_playwright as pr_async_playwright

            return pr_async_playwright, "patchright"
        except Exception:  # noqa: BLE001
            pass
    from playwright.async_api import async_playwright as pw_async_playwright

    return pw_async_playwright, "playwright"


def get_process_create_time(pid: int) -> Optional[float]:
    """Return OS process creation timestamp via ``psutil`` (or ``None``)."""
    try:
        import psutil

        return float(psutil.Process(int(pid)).create_time())
    except Exception:  # noqa: BLE001
        return None


def write_daemon_lock(
    pid: int,
    *,
    profile: str = "research",
    driver: str = "playwright",
    cdp_url: str = "",
    create_time: Optional[float] = None,
    lock_path: Optional[Path] = None,
) -> Path:
    """Write ``PID + process_create_time`` lockfile to ``data/runtime/browser_daemon.lock``."""
    target = Path(lock_path or DEFAULT_LOCKFILE_PATH)
    target.parent.mkdir(parents=True, exist_ok=True)
    ctime = create_time if create_time is not None else get_process_create_time(pid)
    payload = {
        "pid": int(pid),
        "create_time": float(ctime) if ctime is not None else 0.0,
        "profile": str(profile or "research"),
        "driver": str(driver or "playwright"),
        "cdp_url": str(cdp_url or ""),
        "started_at": time.time(),
    }
    target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return target


def read_daemon_lock(lock_path: Optional[Path] = None) -> Optional[dict[str, Any]]:
    """Read the browser daemon lockfile if present and valid JSON."""
    target = Path(lock_path or DEFAULT_LOCKFILE_PATH)
    if not target.is_file():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001
        return None


def clear_daemon_lock(lock_path: Optional[Path] = None) -> bool:
    """Remove the browser daemon lockfile if present."""
    target = Path(lock_path or DEFAULT_LOCKFILE_PATH)
    try:
        target.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def cleanup_stale_daemon_lock(
    lock_path: Optional[Path] = None,
    *,
    tolerance_seconds: float = 2.0,
) -> dict[str, Any]:
    """Safely clean up a stale daemon lockfile using ``PID + process_create_time``.

    NEVER terminates a process whose ``create_time`` does not match the recorded
    ``create_time`` (protecting against OS PID reuse).
    """
    target = Path(lock_path or DEFAULT_LOCKFILE_PATH)
    data = read_daemon_lock(target)
    if not data:
        clear_daemon_lock(target)
        return {"ok": True, "action": "no_lock"}

    pid = int(data.get("pid") or 0)
    recorded_ctime = float(data.get("create_time") or 0.0)
    if pid <= 0 or pid == os.getpid():
        clear_daemon_lock(target)
        return {"ok": True, "action": "cleared_invalid_pid", "pid": pid}

    try:
        import psutil
    except ImportError:
        clear_daemon_lock(target)
        return {"ok": True, "action": "cleared_no_psutil", "pid": pid}

    try:
        proc = psutil.Process(pid)
        actual_ctime = float(proc.create_time())
    except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError):
        clear_daemon_lock(target)
        return {"ok": True, "action": "process_already_gone", "pid": pid}

    if recorded_ctime <= 0.0 or abs(actual_ctime - recorded_ctime) > tolerance_seconds:
        # PID was reused by an unrelated process — NEVER kill it!
        clear_daemon_lock(target)
        return {
            "ok": True,
            "action": "skipped_reused_pid",
            "pid": pid,
            "recorded_create_time": recorded_ctime,
            "actual_create_time": actual_ctime,
        }

    # Matching PID + create_time: safe to terminate orphaned daemon browser
    killed_pids: list[int] = []
    try:
        children = proc.children(recursive=True)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        children = []
    targets = [*children, proc]
    for p in targets:
        try:
            p.terminate()
            killed_pids.append(p.pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    _, alive = psutil.wait_procs(targets, timeout=0.5)
    for p in alive:
        try:
            p.kill()
            if p.pid not in killed_pids:
                killed_pids.append(p.pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    clear_daemon_lock(target)
    return {"ok": True, "action": "terminated_stale_daemon", "pid": pid, "killed_pids": killed_pids}


def resolve_profile_config(
    profile: Optional[str] = None,
    *,
    cdp_url: Optional[str] = None,
    block_heavy_resources: Optional[bool] = None,
) -> dict[str, Any]:
    """Resolve isolated ``research`` vs persistent ``personal`` profile settings."""
    raw_profile = str(profile or os.environ.get("JARVIS_BROWSER_PROFILE") or "research").strip().lower()
    if raw_profile not in BROWSER_PROFILES:
        raw_profile = "research"

    env_cdp = os.environ.get("JARVIS_PLAYWRIGHT_CDP_ENDPOINT", "").strip()
    effective_cdp = str(cdp_url or env_cdp or "").strip()
    if effective_cdp:
        effective_cdp = validate_cdp_endpoint(effective_cdp)

    if raw_profile == "personal":
        env_dir = os.environ.get("JARVIS_PLAYWRIGHT_USER_DATA_DIR", "").strip()
        user_data_dir = Path(env_dir).resolve() if env_dir else PERSONAL_PROFILE_DIR.resolve()
        mode = "cdp_attach" if effective_cdp else "persistent"
        block_heavy = bool(block_heavy_resources) if block_heavy_resources is not None else False
        return {
            "profile": "personal",
            "mode": mode,
            "user_data_dir": str(user_data_dir),
            "cdp_url": effective_cdp,
            "block_heavy_resources": block_heavy,
            "ephemeral": False,
        }

    # Default: research (clean ephemeral/sandboxed context, zero personal cookies)
    block_heavy = True if block_heavy_resources is None else bool(block_heavy_resources)
    return {
        "profile": "research",
        "mode": "isolated",
        "user_data_dir": "",
        "cdp_url": "",
        "block_heavy_resources": block_heavy,
        "ephemeral": True,
    }


def should_abort_research_request(url: str, resource_type: str) -> bool:
    """Return True if a ``research`` profile request is a heavy ad/tracker/font."""
    rtype = str(resource_type or "").lower()
    if rtype in _HEAVY_RESOURCE_TYPES:
        return True
    host = (urlparse(str(url or "")).hostname or "").lower()
    if not host:
        return False
    return any(host == dom or host.endswith(f".{dom}") for dom in _AD_TRACKER_DOMAINS)


async def attach_research_route_filter(context: Any) -> bool:
    """Attach lightweight request-abort filter to a ``research`` context."""
    if context is None or not hasattr(context, "route"):
        return False

    async def _route_handler(route: Any) -> None:
        req = getattr(route, "request", None)
        url = str(getattr(req, "url", "") or "") if req is not None else ""
        rtype = str(getattr(req, "resource_type", "") or "") if req is not None else ""
        if should_abort_research_request(url, rtype):
            try:
                await route.abort()
                return
            except Exception:  # noqa: BLE001
                pass
        try:
            await route.continue_()
        except Exception:  # noqa: BLE001
            pass

    try:
        await context.route("**/*", _route_handler)
        return True
    except Exception:  # noqa: BLE001
        return False


def build_launch_kwargs(
    *,
    stealth: bool = True,
    driver: str = "playwright",
    headless: bool = True,
    channel: Optional[str] = "chrome",
    width: int = 1280,
    height: int = 800,
    persistent: bool = False,
) -> dict[str, Any]:
    """Build Chromium/Chrome launch kwargs, stripping automation leaks when stealth=True."""
    kwargs: dict[str, Any] = {"headless": bool(headless)}
    if persistent:
        kwargs["viewport"] = {"width": int(width), "height": int(height)}
    if channel is not None:
        kwargs["channel"] = channel
    args = [
        "--disable-dev-shm-usage",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    if stealth:
        args.append("--disable-blink-features=AutomationControlled")
        if driver == "patchright" or channel == "chrome":
            kwargs["ignore_default_args"] = ["--enable-automation"]
    kwargs["args"] = args
    return kwargs


def detect_handoff_gate(url: str = "", title: str = "", text: str = "") -> Optional[dict[str, Any]]:
    """Detect login walls, 2FA/OTP, CAPTCHAs, or payment/checkout screens for JIT handoff."""
    combined = "\n".join(str(part or "") for part in (url, title, text[:8000]))
    if not combined.strip():
        return None
    display_url = str(url or "").strip() or "current page"
    for kind, reason, pattern in _HANDOFF_GATE_PATTERNS:
        if pattern.search(combined):
            return {
                "kind": kind,
                "reason": reason,
                "status": "awaiting_human_browser",
                "human_handoff_message": f"Human action needed ({kind}) on {display_url} — complete it and resume",
            }
    return None


@dataclass
class HandoffSession:
    session_id: str
    url: str
    reason: str
    kind: str = "human_gate"
    status: str = "awaiting_human_browser"
    created_at: float = field(default_factory=time.time)
    resumed_at: Optional[float] = None
    note: str = ""
    event: asyncio.Event = field(default_factory=asyncio.Event, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "url": self.url,
            "reason": self.reason,
            "kind": self.kind,
            "status": self.status,
            "created_at": self.created_at,
            "resumed_at": self.resumed_at,
            "note": self.note,
        }


class HandoffManager:
    """Manages JIT human handoff sessions, HUD SSE events, and HTTP resume."""

    def __init__(self) -> None:
        self._sessions: dict[str, HandoffSession] = {}

    def request_handoff(
        self,
        *,
        url: str,
        reason: str,
        kind: str = "human_gate",
        session_id: Optional[str] = None,
        events: Any = None,
    ) -> HandoffSession:
        sid = sanitize_profile_name(session_id) if session_id else f"handoff_{uuid.uuid4().hex[:12]}"
        sess = HandoffSession(
            session_id=sid,
            url=str(url or ""),
            reason=str(reason or "Human verification required"),
            kind=str(kind or "human_gate"),
        )
        self._sessions[sid] = sess
        self._publish_event(
            "browser_handoff_required",
            {
                "session_id": sid,
                "url": sess.url,
                "reason": sess.reason,
                "kind": sess.kind,
                "status": sess.status,
            },
            events=events,
        )
        return sess

    def resume_handoff(
        self,
        session_id: str,
        *,
        note: str = "",
        events: Any = None,
    ) -> dict[str, Any]:
        sess = self._sessions.get(session_id)
        if sess is None:
            return {"ok": False, "error": f"unknown handoff session_id: {session_id}"}
        sess.status = "resumed"
        sess.resumed_at = time.time()
        sess.note = str(note or "")
        sess.event.set()
        self._publish_event(
            "browser_handoff_resumed",
            {
                "session_id": session_id,
                "url": sess.url,
                "status": "resumed",
                "note": sess.note,
            },
            events=events,
        )
        return {"ok": True, **sess.to_dict()}

    async def wait_for_resume(self, session_id: str, *, timeout: float = 300.0) -> dict[str, Any]:
        sess = self._sessions.get(session_id)
        if sess is None:
            return {"ok": False, "error": f"unknown handoff session_id: {session_id}"}
        try:
            await asyncio.wait_for(sess.event.wait(), timeout=max(0.1, float(timeout)))
            return {"ok": True, **sess.to_dict()}
        except asyncio.TimeoutError:
            return {"ok": False, "timed_out": True, **sess.to_dict()}

    def get_session(self, session_id: str) -> Optional[dict[str, Any]]:
        sess = self._sessions.get(session_id)
        return sess.to_dict() if sess is not None else None

    def list_sessions(self) -> list[dict[str, Any]]:
        return [s.to_dict() for s in self._sessions.values()]

    @staticmethod
    def _publish_event(event_type: str, payload: dict[str, Any], *, events: Any = None) -> None:
        bus = events
        if bus is None:
            try:
                from jarvis_one.gateway.routes import get_events

                bus = get_events()
            except Exception:  # noqa: BLE001
                bus = None
        if bus is not None and hasattr(bus, "publish"):
            try:
                bus.publish(event_type, payload)
            except Exception:  # noqa: BLE001
                pass


class BrowserDaemon:
    """Singleton coordinator for warm browser daemon lifecycle, profile split, and handoff."""

    def __init__(
        self,
        *,
        ttl_seconds: float = DEFAULT_DAEMON_TTL_SECONDS,
        lock_path: Optional[Path] = None,
    ) -> None:
        self.ttl_seconds = float(ttl_seconds)
        self.lock_path = Path(lock_path or DEFAULT_LOCKFILE_PATH)
        self.handoff = HandoffManager()
        self.active_profile: str = "research"
        self.active_driver: str = "playwright"
        self.stealth_enabled: bool = True

    def status(self) -> dict[str, Any]:
        pr = detect_patchright()
        lock = read_daemon_lock(self.lock_path)
        return {
            "ok": True,
            "ttl_seconds": self.ttl_seconds,
            "active_profile": self.active_profile,
            "active_driver": self.active_driver,
            "stealth_enabled": self.stealth_enabled,
            "patchright": pr,
            "lock": lock,
            "pending_handoffs": [
                s for s in self.handoff.list_sessions() if s.get("status") == "awaiting_human_browser"
            ],
        }


_DAEMON_SINGLETON: Optional[BrowserDaemon] = None


def get_browser_daemon() -> BrowserDaemon:
    """Return the process-wide ``BrowserDaemon`` singleton."""
    global _DAEMON_SINGLETON
    if _DAEMON_SINGLETON is None:
        raw_ttl = os.environ.get("JARVIS_BROWSER_DAEMON_TTL_S", "").strip()
        ttl = DEFAULT_DAEMON_TTL_SECONDS
        if raw_ttl:
            try:
                val = float(raw_ttl)
                if val > 0:
                    ttl = val
            except ValueError:
                pass
        _DAEMON_SINGLETON = BrowserDaemon(ttl_seconds=ttl)
    return _DAEMON_SINGLETON

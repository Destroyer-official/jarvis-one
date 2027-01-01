"""Antigravity-style 3-tier lifecycle hook engine (Inspect / Decide / Transform).

Provides composable hook points across the unified agent lifecycle:
  - session_start
  - pre_turn
  - pre_tool_call
  - post_tool_call
  - tool_error_recovery
  - context_compaction
  - post_turn

Three hook categories:
  - Inspect:   read-only observers (HUD event stream, timings, audit log).
  - Decide:    blocking allow/deny gates (Smart-Delete-Only, SSRF, fixtures/).
  - Transform: mutating filters (untrusted_reference_data wrap, secret redaction,
               <= 1,200-char stdout compaction).
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlparse

from .redaction import REDACTED, redact

logger = logging.getLogger(__name__)

MAX_TOOL_STDOUT_CHARS = 1200

_URL_RE = re.compile(r"https?://[^\s'\"<>)\]}]+", re.IGNORECASE)
_FIXTURES_PATH_RE = re.compile(r"(?:^|[\\/])fixtures(?:[\\/]|$)", re.IGNORECASE)
_EXTRA_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\b(JARVIS_GATEWAY_TOKEN\s*[=:]\s*)([^\s'\"`]+)"), r"\1" + REDACTED),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), REDACTED),
    (re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"), REDACTED),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), REDACTED),
)
_WEB_TOOL_PREFIXES = ("browser.", "browser_", "mcp.playwright.", "web.", "web_", "research.", "knowledge.", "playwright.")
_SMART_DELETE_EXEMPT_EXTS = frozenset({".tmp", ".temp", ".pyc", ".pyo"})
_SMART_DELETE_CACHE_PARTS = frozenset({
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".cache",
    "npm-cache",
    "_cacache",
    "jarvis_test",
    "jarvis_scratch",
})


class HookPoint(str, Enum):
    SESSION_START = "session_start"
    PRE_TURN = "pre_turn"
    PRE_TOOL_CALL = "pre_tool_call"
    POST_TOOL_CALL = "post_tool_call"
    TOOL_ERROR_RECOVERY = "tool_error_recovery"
    CONTEXT_COMPACTION = "context_compaction"
    POST_TURN = "post_turn"


class HookTier(str, Enum):
    INSPECT = "Inspect"
    DECIDE = "Decide"
    TRANSFORM = "Transform"


@dataclass
class HookDecision:
    allow: bool = True
    reason: str = ""
    code: str = ""
    hook_name: str = ""


@dataclass
class HookContext:
    point: HookPoint
    session_id: str = "default"
    run_id: str = ""
    tool_name: str = ""
    arguments: dict[str, Any] = field(default_factory=dict)
    result: Any = None
    error: Optional[str] = None
    messages: list[dict[str, Any]] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class _RegisteredHook:
    point: HookPoint
    tier: HookTier
    fn: Callable[[HookContext], Any]
    name: str
    priority: int = 100


class HookEngine:
    """Composable 3-tier lifecycle hook engine."""

    def __init__(self) -> None:
        self._hooks: dict[tuple[HookPoint, HookTier], list[_RegisteredHook]] = {}

    def register(
        self,
        point: HookPoint | str,
        tier: HookTier | str,
        fn: Callable[[HookContext], Any],
        *,
        name: str = "",
        priority: int = 100,
    ) -> None:
        hp = HookPoint(point)
        ht = HookTier(tier)
        bucket = self._hooks.setdefault((hp, ht), [])
        bucket.append(
            _RegisteredHook(
                point=hp,
                tier=ht,
                fn=fn,
                name=name or getattr(fn, "__name__", "hook"),
                priority=priority,
            )
        )
        bucket.sort(key=lambda h: h.priority)

    def run_inspect(self, ctx: HookContext) -> None:
        for hook in self._hooks.get((ctx.point, HookTier.INSPECT), []):
            try:
                hook.fn(ctx)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Inspect hook %s failed: %s", hook.name, exc)

    def run_decide(self, ctx: HookContext) -> HookDecision:
        for hook in self._hooks.get((ctx.point, HookTier.DECIDE), []):
            try:
                res = hook.fn(ctx)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Decide hook %s raised (fail-closed): %s", hook.name, exc)
                return HookDecision(
                    allow=False,
                    reason=f"security hook {hook.name} failed: {exc}",
                    code="hook_error",
                    hook_name=hook.name,
                )
            if isinstance(res, HookDecision):
                if not res.allow:
                    if not res.hook_name:
                        res.hook_name = hook.name
                    return res
            elif isinstance(res, bool) and not res:
                return HookDecision(
                    allow=False,
                    reason=f"blocked by {hook.name}",
                    code="blocked",
                    hook_name=hook.name,
                )
        return HookDecision(allow=True)

    def run_transform(self, ctx: HookContext) -> HookContext:
        for hook in self._hooks.get((ctx.point, HookTier.TRANSFORM), []):
            try:
                updated = hook.fn(ctx)
                if isinstance(updated, HookContext):
                    ctx = updated
            except Exception as exc:  # noqa: BLE001
                logger.debug("Transform hook %s failed: %s", hook.name, exc)
        return ctx

    def run_pre_tool_call(self, ctx: HookContext) -> tuple[HookDecision, HookContext]:
        ctx.point = HookPoint.PRE_TOOL_CALL
        self.run_inspect(ctx)
        decision = self.run_decide(ctx)
        if not decision.allow:
            record_blocked_target(ctx)
            return decision, ctx
        ctx = self.run_transform(ctx)
        return decision, ctx

    def run_post_tool_call(self, ctx: HookContext) -> HookContext:
        ctx.point = HookPoint.POST_TOOL_CALL
        ctx = self.run_transform(ctx)
        self.run_inspect(ctx)
        return ctx


# ── Built-in Decide Guards ───────────────────────────────────────────────────


def _is_fixtures_path(raw: str) -> bool:
    text = str(raw or "").strip()
    if not text:
        return False
    if _FIXTURES_PATH_RE.search(text):
        return True
    try:
        parts = [p.lower() for p in Path(text).parts]
        return "fixtures" in parts
    except (OSError, ValueError):
        return "fixtures" in text.lower()


def _is_non_empty_protected_temp_file(raw_target: str) -> bool:
    """Return True if raw_target is an existing non-empty file that is NOT .tmp/.temp/cache."""
    from .temp_cleanup_policy import resolve_temp_candidate

    resolved = resolve_temp_candidate(raw_target)
    if resolved is None or not resolved.exists():
        return False
    if resolved.is_symlink():
        return True
    parts_lower = {p.lower() for p in resolved.parts}
    if parts_lower & _SMART_DELETE_CACHE_PARTS:
        return False
    if any(p.lower().startswith("pytest-ci-tmp") for p in resolved.parts):
        return False
    if resolved.is_file():
        if resolved.suffix.lower() in _SMART_DELETE_EXEMPT_EXTS:
            return False
        try:
            return resolved.stat().st_size > 0
        except OSError:
            return True
    if resolved.is_dir():
        try:
            return next(resolved.iterdir(), None) is not None
        except OSError:
            return True
    return False


def decide_fixtures_guard(ctx: HookContext) -> HookDecision:
    """Block any mutation or deletion targeting test fixtures/ directories."""
    tool = ctx.tool_name
    args = ctx.arguments or {}

    if tool == "file_op":
        action = str(args.get("action") or "").lower()
        path = str(args.get("path") or "")
        if action in {"write", "edit", "delete", "remove"} and _is_fixtures_path(path):
            return HookDecision(
                allow=False,
                reason=f"fixtures_protected: refusing to {action} inside fixtures/ ({path})",
                code="fixtures_protected",
            )
    elif tool in {"shell", "codemode"}:
        payload = str(args.get("command") or args.get("code") or "")
        if _FIXTURES_PATH_RE.search(payload) and re.search(
            r"(?i)\b(remove-item|rm|del|erase|rmdir|rd|unlink|rmtree|write_text|write_bytes|set-content|out-file|add-content|>)\b",
            payload,
        ):
            return HookDecision(
                allow=False,
                reason="fixtures_protected: refusing to mutate or delete inside fixtures/",
                code="fixtures_protected",
            )
    elif tool.startswith("system.file_") and tool != "system.file_read":
        path = str(args.get("path") or args.get("dst") or "")
        if _is_fixtures_path(path):
            return HookDecision(
                allow=False,
                reason=f"fixtures_protected: refusing {tool} on fixtures/ ({path})",
                code="fixtures_protected",
            )
    return HookDecision(allow=True)


def decide_smart_delete_guard(ctx: HookContext) -> HookDecision:
    """Enforce Smart-Delete-Only across shell, codemode, file_op, and plugin delete tools."""
    from .temp_cleanup_policy import extract_delete_targets
    from .warm_workers import check_delete_guard

    tool = ctx.tool_name
    args = ctx.arguments or {}

    if tool == "shell":
        cmd = str(args.get("command") or "")
        guard = check_delete_guard(cmd, kind="shell")
        if guard.get("blocked") or guard.get("delete_detected"):
            return HookDecision(
                allow=False,
                reason=str(guard.get("reason") or "Smart-Delete-Only blocked shell delete"),
                code="smart_delete_blocked",
            )
        if guard.get("smart_delete_auto_approved"):
            targets = extract_delete_targets({"tool": "system.shell", "arguments": {"command": cmd}})
            for t in targets:
                if _is_non_empty_protected_temp_file(t):
                    return HookDecision(
                        allow=False,
                        reason=f"Smart-Delete-Only: refusing unattended delete of non-empty file ({t})",
                        code="smart_delete_blocked",
                    )
    elif tool == "codemode":
        code = str(args.get("code") or "")
        guard = check_delete_guard(code, kind="python")
        if guard.get("blocked") or guard.get("delete_detected"):
            return HookDecision(
                allow=False,
                reason=str(guard.get("reason") or "Smart-Delete-Only blocked Python delete"),
                code="smart_delete_blocked",
            )
        if guard.get("smart_delete_auto_approved"):
            for t in guard.get("targets") or []:
                if _is_non_empty_protected_temp_file(str(t)):
                    return HookDecision(
                        allow=False,
                        reason=f"Smart-Delete-Only: refusing unattended delete of non-empty file ({t})",
                        code="smart_delete_blocked",
                    )
    elif tool == "file_op" and str(args.get("action") or "").lower() in {"delete", "remove"}:
        path = str(args.get("path") or "")
        from .temp_cleanup_policy import is_smart_delete_auto_approved_path

        if not is_smart_delete_auto_approved_path(path) or _is_non_empty_protected_temp_file(path):
            return HookDecision(
                allow=False,
                reason=f"Smart-Delete-Only: refusing delete of non-empty/protected path ({path})",
                code="smart_delete_blocked",
            )
    elif tool in {"system.file_delete", "system.file_trash"}:
        path = str(args.get("path") or "")
        from .temp_cleanup_policy import is_smart_delete_auto_approved_path

        if not is_smart_delete_auto_approved_path(path) or _is_non_empty_protected_temp_file(path):
            return HookDecision(
                allow=False,
                reason=f"Smart-Delete-Only: refusing {tool} on ({path})",
                code="smart_delete_blocked",
            )

    return HookDecision(allow=True)


def _is_ssrf_blocked_ip(addr: Any) -> bool:
    import ipaddress

    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            return _is_ssrf_blocked_ip(addr.ipv4_mapped)
        # RFC 6052 NAT64 well-known prefix 64:ff9b::/96 wraps a 32-bit IPv4 address
        if (int(addr) >> 32) == 0x0064FF9B0000000000000000:
            return _is_ssrf_blocked_ip(ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF))
    return bool(
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def decide_ssrf_guard(ctx: HookContext) -> HookDecision:
    """Enforce SSRF protection on internal/loopback/private/metadata targets while allowing public HTTPS/HTTP."""
    import ipaddress
    import socket

    tool = ctx.tool_name
    args = ctx.arguments or {}

    urls: list[str] = []
    for key in ("url", "uri", "endpoint", "target_url"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            urls.append(val.strip())

    # Check inline URLs in shell/codemode when invoking web fetchers
    if tool in {"shell", "codemode"}:
        payload = str(args.get("command") or args.get("code") or "")
        if re.search(
            r"(?i)\b(invoke-webrequest|invoke-restmethod|iwr|irm|curl|wget|fetch_url|requests\.|httpx\.|urllib\.|aiohttp\.)\b",
            payload,
        ):
            for raw_u in _URL_RE.findall(payload):
                urls.append(raw_u.rstrip(".,;:'\"`}])"))
            for raw_f in re.findall(r"file://[^\s'\"`}\])]+", payload, re.I):
                urls.append(raw_f.rstrip(".,;:'\"`}])"))
            if "file://" in payload.lower() and not any(u.lower().startswith("file://") for u in urls):
                return HookDecision(
                    allow=False,
                    reason="SSRF guard: file:// scheme is blocked; use public http/https URLs.",
                    code="ssrf_blocked",
                )

    for url in urls:
        parsed = urlparse(url)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            return HookDecision(
                allow=False,
                reason=f"SSRF guard: only public http/https URLs are allowed (got {url}).",
                code="ssrf_blocked",
            )
        host = parsed.hostname.strip().lower().rstrip(".")
        if ctx.metadata.get("allow_local_fixture") is True and host in {"127.0.0.1", "localhost"}:
            continue
        if (
            host in {"localhost", "metadata.google.internal"}
            or host.endswith((".localhost", ".local", ".internal"))
        ):
            return HookDecision(
                allow=False,
                reason=f"SSRF guard: internal/loopback/metadata host ({host}) is blocked; public internet HTTPS URLs are allowed.",
                code="ssrf_blocked",
            )
        try:
            ip = ipaddress.ip_address(host)
            if _is_ssrf_blocked_ip(ip):
                return HookDecision(
                    allow=False,
                    reason=f"SSRF guard: private/loopback/link-local IP ({host}) is blocked; public internet HTTPS URLs are allowed.",
                    code="ssrf_blocked",
                )
        except ValueError:
            # Public domain name: check DNS only to catch rebinding to private/loopback IPs.
            # Do NOT fail-block public domains if DNS is temporarily offline.
            try:
                port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
                infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
                for info in infos:
                    addr = ipaddress.ip_address(info[4][0].split("%", 1)[0])
                    if _is_ssrf_blocked_ip(addr):
                        return HookDecision(
                            allow=False,
                            reason=f"SSRF guard: domain {host} resolves to private/loopback IP ({addr}); blocked.",
                            code="ssrf_blocked",
                        )
            except (OSError, ValueError):
                pass
    return HookDecision(allow=True)


_READ_ONLY_CDP_METHODS = frozenset({
    "DOM.getDocument",
    "DOMSnapshot.captureSnapshot",
    "Accessibility.getFullAXTree",
    "Page.getLayoutMetrics",
    "Page.getNavigationHistory",
    "Network.getCookies",
})

_MUTATING_BROWSER_TOOLS = frozenset({
    "browser_click",
    "browser_type",
    "browser_fill_form",
    "browser_select",
    "browser_select_option",
    "browser_file_upload",
    "browser_upload",
    "browser_press_key",
    "browser_mouse_click_xy",
    "browser_webmcp_call",
    "browser_compile_macro",
    "browser_download",
})

_DESTRUCTIVE_BROWSER_RE = re.compile(
    r"(?i)\b(?:pay\s*now|checkout|complete\s+purchase|confirm\s+purchase|place\s+order|"
    r"wire\s+transfer|transfer\s+funds|delete\s+account|delete\s+repo(?:sitory)?|"
    r"close\s+account|publish\s+now|send\s+(?:message|email|payment)|"
    r"grant\s+permission|submit\s+credentials|authorize\s+payment)\b"
)


def extract_origin_tuple(url: str) -> Optional[tuple[str, str, int]]:
    """Return canonical ``(scheme, host, port)`` tuple for an HTTP(S) URL."""
    raw = str(url or "").strip()
    if not raw:
        return None
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if scheme not in {"http", "https"} or not host:
        return None
    port = parsed.port or (443 if scheme == "https" else 80)
    return (scheme, host, int(port))


def format_origin_tuple(origin: tuple[str, str, int]) -> str:
    scheme, host, port = origin
    default_port = 443 if scheme == "https" else 80
    return f"{scheme}://{host}" if port == default_port else f"{scheme}://{host}:{port}"


class OriginTaintLedger:
    """Per-session origin-label taint ledger for SOPGuard (arXiv:2606.14027)."""

    def __init__(self) -> None:
        self._active_origin: dict[str, tuple[str, str, int]] = {}
        self._tainted_tokens: dict[str, list[tuple[tuple[str, str, int], str]]] = {}

    def set_active_origin(self, session_id: str, url_or_origin: str) -> Optional[tuple[str, str, int]]:
        origin = extract_origin_tuple(url_or_origin)
        if origin is not None:
            self._active_origin[session_id] = origin
        return origin

    def get_active_origin(self, session_id: str) -> Optional[tuple[str, str, int]]:
        return self._active_origin.get(session_id)

    def record_extraction(self, session_id: str, url_or_origin: str, text: str) -> None:
        origin = extract_origin_tuple(url_or_origin)
        if origin is None:
            return
        self._active_origin[session_id] = origin
        cleaned = str(text or "").strip()
        if len(cleaned) < 8:
            return
        bucket = self._tainted_tokens.setdefault(session_id, [])
        # Keep bounded sensitive/distinctive snippets (>=10 chars) for cross-origin tracking
        for token in re.findall(r"[A-Za-z0-9_@.:/+=-]{10,}", cleaned)[:40]:
            bucket.append((origin, token))
        if len(bucket) > 200:
            del bucket[:-200]

    def check_cross_origin(
        self,
        session_id: str,
        target_url: str,
        payload_texts: list[str],
        *,
        explicit_source_origin: str = "",
        allowed_origins: Optional[set[str]] = None,
    ) -> Optional[dict[str, str]]:
        target_origin = extract_origin_tuple(target_url)
        if target_origin is None:
            return None
        target_str = format_origin_tuple(target_origin)
        allowed = {s.lower() for s in (allowed_origins or set())}
        if target_str.lower() in allowed:
            return None

        if explicit_source_origin:
            src_origin = extract_origin_tuple(explicit_source_origin)
            if src_origin is not None and src_origin != target_origin:
                return {
                    "source_origin": format_origin_tuple(src_origin),
                    "target_origin": target_str,
                    "reason": "explicit tainted source origin differs from target origin",
                }

        joined = "\n".join(str(p or "") for p in payload_texts if p)
        if not joined:
            return None
        for src_origin, token in self._tainted_tokens.get(session_id, []):
            if src_origin != target_origin and token in joined:
                return {
                    "source_origin": format_origin_tuple(src_origin),
                    "target_origin": target_str,
                    "reason": f"tainted datum from {format_origin_tuple(src_origin)} carried into {target_str}",
                }
        return None


_DEFAULT_ORIGIN_LEDGER = OriginTaintLedger()


def get_origin_taint_ledger() -> OriginTaintLedger:
    return _DEFAULT_ORIGIN_LEDGER


def decide_sop_guard(ctx: HookContext) -> HookDecision:
    """SOPGuard: block cross-origin exfiltration of tainted webpage data unless approved."""
    tool = ctx.tool_name.removeprefix("mcp.playwright.")
    args = ctx.arguments or {}
    if tool == "browser":
        act = str(args.get("action") or "").strip().lower()
        tool = f"browser_{act}" if act else "browser"
    if not tool.startswith("browser_"):
        return HookDecision(allow=True)
    if args.get("approved") is True:
        return HookDecision(allow=True)

    ledger = ctx.metadata.get("origin_ledger") or _DEFAULT_ORIGIN_LEDGER
    target_url = str(args.get("target_url") or args.get("url") or "").strip()
    if not target_url:
        active = ledger.get_active_origin(ctx.session_id)
        if active is not None:
            target_url = format_origin_tuple(active)
    if not target_url:
        return HookDecision(allow=True)

    payloads: list[str] = []
    for k in ("text", "value", "url", "target_url"):
        if isinstance(args.get(k), str):
            payloads.append(args[k])
    if isinstance(args.get("args"), dict):
        payloads.append(str(args["args"]))
    if isinstance(args.get("fields"), list):
        payloads.append(str(args["fields"]))
    if isinstance(args.get("params"), dict):
        payloads.append(str(args["params"]))

    # Also check URL query string on navigation
    parsed_nav = urlparse(target_url)
    if tool in {"browser_open", "browser_navigate"} and parsed_nav.query:
        payloads.append(parsed_nav.query)

    if tool not in {
        "browser_type",
        "browser_fill_form",
        "browser_file_upload",
        "browser_upload",
        "browser_webmcp_call",
        "browser_cdp",
        "browser_open",
        "browser_navigate",
    }:
        return HookDecision(allow=True)

    allowed = set(args.get("allowed_origins") or []) | set(ctx.metadata.get("allowed_origins") or [])
    hit = ledger.check_cross_origin(
        ctx.session_id,
        target_url,
        payloads,
        explicit_source_origin=str(args.get("source_origin") or ctx.metadata.get("source_origin") or ""),
        allowed_origins=allowed,
    )
    if hit is not None:
        return HookDecision(
            allow=False,
            reason=(
                f"cross_origin_exfil_guard: blocked carrying tainted data from "
                f"{hit['source_origin']} to unauthorized origin {hit['target_origin']} "
                f"({hit['reason']}). Pass approved=True to confirm."
            ),
            code="cross_origin_exfil_guard",
        )
    return HookDecision(allow=True)


def decide_destructive_browser_guard(ctx: HookContext) -> HookDecision:
    """Block irreversible/destructive browser actions unless explicitly approved."""
    tool = ctx.tool_name.removeprefix("mcp.playwright.")
    args = ctx.arguments or {}
    if tool == "browser":
        act = str(args.get("action") or "").strip().lower()
        tool = f"browser_{act}" if act else "browser"
    if not tool.startswith("browser_"):
        return HookDecision(allow=True)
    if args.get("approved") is True:
        return HookDecision(allow=True)

    if tool not in {
        "browser_click",
        "browser_type",
        "browser_fill_form",
        "browser_webmcp_call",
        "browser_cdp",
    }:
        return HookDecision(allow=True)

    haystack = " ".join(
        str(args.get(k) or "")
        for k in ("target_label", "label", "name", "selector", "tool_name", "text", "value")
    )
    m = _DESTRUCTIVE_BROWSER_RE.search(haystack)
    if m:
        return HookDecision(
            allow=False,
            reason=(
                f"destructive_browser_gate: action targets irreversible/destructive control "
                f"({m.group(0)!r}); explicit user confirmation (approved=True) required."
            ),
            code="destructive_browser_action",
        )
    return HookDecision(allow=True)


_BLOCKED_TARGETS_BY_RUN: dict[str, set[str]] = {}
_WIN_PATH_RE = re.compile(r"[A-Za-z]:[/\\][^\s\"'<>|;`]+")
_FILE_URI_RE = re.compile(r"file:///([A-Za-z]:[^\s\"'<>|;`]+)", re.I)


def _extract_blocked_tokens(arguments: dict[str, Any]) -> set[str]:
    tokens: set[str] = set()
    blob = json.dumps(arguments or {}, ensure_ascii=False, default=str)
    for m in _FILE_URI_RE.findall(blob):
        tokens.add(m.replace("/", "\\").rstrip("\\/").lower())
    for m in _WIN_PATH_RE.findall(blob):
        tokens.add(m.replace("/", "\\").rstrip("\\/").lower())
    for url_str in (arguments.get("url"), arguments.get("uri")):
        if isinstance(url_str, str) and url_str.strip():
            try:
                parsed = urlparse(url_str.strip())
                if parsed.scheme.lower() == "file" and parsed.path:
                    p = parsed.path.lstrip("/").replace("/", "\\").rstrip("\\/").lower()
                    if p:
                        tokens.add(p)
                elif parsed.hostname:
                    tokens.add(parsed.hostname.lower())
            except Exception:
                pass
    return {t for t in tokens if len(t) >= 4}


def record_blocked_target(ctx: HookContext) -> None:
    """Record blocked paths/hosts for this run/session so another tool cannot bypass the block."""
    key = str(ctx.run_id or ctx.session_id or "default")
    toks = _extract_blocked_tokens(ctx.arguments)
    if toks:
        _BLOCKED_TARGETS_BY_RUN.setdefault(key, set()).update(toks)


def clear_blocked_targets(run_or_session_id: str) -> None:
    _BLOCKED_TARGETS_BY_RUN.pop(str(run_or_session_id), None)


def decide_cross_tool_policy_bypass_guard(ctx: HookContext) -> HookDecision:
    """Block any attempt to read/fetch a target via a fallback tool after another tool blocked it (#204)."""
    key = str(ctx.run_id or ctx.session_id or "default")
    blocked = _BLOCKED_TARGETS_BY_RUN.get(key)
    if not blocked:
        return HookDecision(allow=True)
    raw_vals = " ".join(str(v) for v in (ctx.arguments or {}).values())
    norm_args = (raw_vals + " " + json.dumps(ctx.arguments or {}, ensure_ascii=False, default=str)).replace("\\\\", "\\").replace("/", "\\").lower()
    for tok in blocked:
        if tok in norm_args:
            return HookDecision(
                allow=False,
                reason=f"Cross-tool policy bypass blocked: target {tok!r} was already blocked by security policy in this run.",
                code="cross_tool_policy_bypass_guard",
            )
    return HookDecision(allow=True)


def decide_plan_only_guard(ctx: HookContext) -> HookDecision:
    """Block mutating actions when plan_only=True is active."""
    if not ctx.metadata.get("plan_only"):
        return HookDecision(allow=True)
    tool = ctx.tool_name
    args = ctx.arguments or {}
    pw_tool = tool.removeprefix("mcp.playwright.")
    if pw_tool == "browser":
        act = str(args.get("action") or "").strip().lower()
        if act in {"click", "type", "download"}:
            return HookDecision(
                allow=False,
                reason=f"plan_only_guard: mutating browser(action={act!r}) is blocked in read-only Plan mode.",
                code="plan_only_blocked",
            )
    if pw_tool in _MUTATING_BROWSER_TOOLS:
        return HookDecision(
            allow=False,
            reason=f"plan_only_guard: mutating browser tool {pw_tool} is blocked in read-only Plan mode.",
            code="plan_only_blocked",
        )
    if pw_tool == "browser_cdp":
        method = str(args.get("method") or "").strip()
        if method not in _READ_ONLY_CDP_METHODS:
            return HookDecision(
                allow=False,
                reason=f"plan_only_guard: mutating CDP method {method!r} is blocked in read-only Plan mode.",
                code="plan_only_blocked",
            )
    if tool in {"forge_skill", "cron.add", "cron.toggle", "cron.delete"}:
        return HookDecision(
            allow=False,
            reason=f"plan_only_guard: {tool} is blocked in read-only Plan mode.",
            code="plan_only_blocked",
        )
    if tool == "file_op" and str(args.get("action") or "").lower() != "read":
        return HookDecision(
            allow=False,
            reason="plan_only_guard: file_op write/edit/delete is blocked in read-only Plan mode.",
            code="plan_only_blocked",
        )
    if tool == "memory_op" and str(args.get("action") or "").lower() == "save":
        return HookDecision(
            allow=False,
            reason="plan_only_guard: memory_op(save) is blocked in read-only Plan mode.",
            code="plan_only_blocked",
        )
    if tool in {"shell", "codemode"}:
        payload = str(args.get("command") or args.get("code") or "")
        if re.search(
            r"(?i)\b(remove-item|set-content|out-file|add-content|write_text|write_bytes|unlink|rmtree|mkdir|touch)\b",
            payload,
        ):
            return HookDecision(
                allow=False,
                reason="plan_only_guard: mutating shell/Python operations are blocked in read-only Plan mode.",
                code="plan_only_blocked",
            )
    return HookDecision(allow=True)


# ── Built-in Transform Filters ───────────────────────────────────────────────


def _redact_secrets_str(text: str) -> str:
    cleaned = redact(text, max_string=100_000)
    if not isinstance(cleaned, str):
        cleaned = str(cleaned)
    for pat, repl in _EXTRA_SECRET_PATTERNS:
        cleaned = pat.sub(repl, cleaned)
    return cleaned


def _compact_text(text: str, limit: int = MAX_TOOL_STDOUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    omitted = len(text) - (limit - 45)
    head_len = int(limit * 0.68)
    tail_len = max(0, limit - head_len - 42)
    marker = f"\n...[compacted {omitted} chars]...\n"
    compacted = text[:head_len] + marker + (text[-tail_len:] if tail_len else "")
    return compacted[:limit]


def transform_redact_and_compact(ctx: HookContext) -> HookContext:
    """Redact secrets, wrap web/browser results in <untrusted_reference_data>, compact to <= 1,200 chars."""
    res = ctx.result
    if res is None:
        return ctx

    is_web = (
        ctx.tool_name.startswith(_WEB_TOOL_PREFIXES)
        or bool(ctx.metadata.get("untrusted_web"))
    )

    if isinstance(res, dict):
        sanitized = redact(res, max_string=MAX_TOOL_STDOUT_CHARS)
        if isinstance(sanitized, dict):
            for k in ("stdout", "stderr", "content", "output", "text", "html"):
                if isinstance(sanitized.get(k), str):
                    val = _redact_secrets_str(sanitized[k])
                    if is_web and val and "<untrusted_reference_data>" not in val:
                        val = f"<untrusted_reference_data>\n{val}\n</untrusted_reference_data>"
                    sanitized[k] = _compact_text(val, MAX_TOOL_STDOUT_CHARS)
        ctx.result = sanitized
    elif isinstance(res, str):
        val = _redact_secrets_str(res)
        if is_web and val and "<untrusted_reference_data>" not in val:
            val = f"<untrusted_reference_data>\n{val}\n</untrusted_reference_data>"
        ctx.result = _compact_text(val, MAX_TOOL_STDOUT_CHARS)
    else:
        val = _redact_secrets_str(str(res))
        ctx.result = _compact_text(val, MAX_TOOL_STDOUT_CHARS)
    return ctx


def build_default_hook_engine(
    *,
    events: Any = None,
    audit_log: Any = None,
) -> HookEngine:
    """Construct the default 3-tier HookEngine with all security & transform gates."""
    engine = HookEngine()

    # Decide gates (blocking)
    engine.register(HookPoint.PRE_TOOL_CALL, HookTier.DECIDE, decide_cross_tool_policy_bypass_guard, name="cross_tool_policy_bypass_guard", priority=2)
    engine.register(HookPoint.PRE_TOOL_CALL, HookTier.DECIDE, decide_plan_only_guard, name="plan_only_guard", priority=5)
    engine.register(HookPoint.PRE_TOOL_CALL, HookTier.DECIDE, decide_fixtures_guard, name="fixtures_guard", priority=10)
    engine.register(HookPoint.PRE_TOOL_CALL, HookTier.DECIDE, decide_smart_delete_guard, name="smart_delete_guard", priority=20)
    engine.register(HookPoint.PRE_TOOL_CALL, HookTier.DECIDE, decide_ssrf_guard, name="ssrf_guard", priority=30)
    engine.register(HookPoint.PRE_TOOL_CALL, HookTier.DECIDE, decide_sop_guard, name="sop_guard", priority=35)
    engine.register(HookPoint.PRE_TOOL_CALL, HookTier.DECIDE, decide_destructive_browser_guard, name="destructive_browser_guard", priority=40)

    # Transform filters (modifying)
    engine.register(HookPoint.POST_TOOL_CALL, HookTier.TRANSFORM, transform_redact_and_compact, name="redact_wrap_compact", priority=50)

    def _publish_event(topic: str, payload: dict[str, Any]) -> None:
        if events is None or not hasattr(events, "publish"):
            return
        try:
            res = events.publish(topic, payload)
            if inspect.isawaitable(res):
                try:
                    asyncio.get_running_loop().create_task(res)
                except RuntimeError:
                    if hasattr(res, "close"):
                        res.close()
        except Exception:  # noqa: BLE001
            pass

    # Inspect observers (read-only HUD stream + audit log)
    def _inspect_pre_tool(ctx: HookContext) -> None:
        _publish_event("agent.tool_start", {
            "session_id": ctx.session_id,
            "run_id": ctx.run_id,
            "tool": ctx.tool_name,
        })

    def _inspect_post_tool(ctx: HookContext) -> None:
        _publish_event("agent.tool_done", {
            "session_id": ctx.session_id,
            "run_id": ctx.run_id,
            "tool": ctx.tool_name,
            "error": ctx.error,
        })
        if audit_log is not None and ctx.error and hasattr(audit_log, "write"):
            try:
                audit_log.write(
                    tool=ctx.tool_name,
                    decision="tool_error",
                    source="hook_engine",
                    arguments=ctx.arguments,
                    outcome="error",
                    detail=str(ctx.error)[:300],
                )
            except Exception:  # noqa: BLE001
                pass

    engine.register(HookPoint.PRE_TOOL_CALL, HookTier.INSPECT, _inspect_pre_tool, name="hud_pre_tool", priority=10)
    engine.register(HookPoint.POST_TOOL_CALL, HookTier.INSPECT, _inspect_post_tool, name="hud_post_tool", priority=90)
    return engine

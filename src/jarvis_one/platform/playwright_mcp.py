"""Local stdio MCP server for real browser automation via Playwright.

Exposes token-lean, Ring-3-safe browser automation tools over the Model Context
Protocol (``stdio`` transport) using locally installed Chromium / Chrome / Edge
— no Node ``npx`` dependency required.

Session modes:
* ``isolated`` (default): ephemeral in-memory context; full browser closes on
  idle/shutdown and sweeps orphan child PIDs if shutdown hangs.
* ``persistent`` (``--user-data-dir`` / ``JARVIS_PLAYWRIGHT_USER_DATA_DIR``):
  preserves cookies and sessions on disk; full browser closes cleanly on idle.
* ``cdp_attach`` (``--cdp-endpoint`` / ``JARVIS_PLAYWRIGHT_CDP_ENDPOINT``):
  attaches to an already-running browser via ``chromium.connect_over_cdp``.
  Shutdown ONLY disconnects Playwright (``pw.stop()``) — never calls
  ``browser.close()`` or sweeps the user's browser PIDs.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import sys
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

import mcp.types as types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from jarvis_one.desktop.browser_profiles import (
    BROWSER_SESSION_MODES,
    validate_cdp_endpoint,
)
from jarvis_one.platform.browser_cdp_indexer import (
    collect_3source_cdp_elements,
    discover_webmcp_tools,
    execute_webmcp_tool,
    precheck_action_target,
)
from jarvis_one.platform.browser_daemon import (
    attach_research_route_filter,
    build_launch_kwargs,
    cleanup_stale_daemon_lock,
    clear_daemon_lock,
    detect_handoff_gate,
    get_async_playwright,
    get_browser_daemon,
    resolve_profile_config,
    write_daemon_lock,
)
from jarvis_one.platform.injection_guard import wrap_untrusted_reference
from jarvis_one.platform.paths import DATA_DIR

DEFAULT_IDLE_TIMEOUT_SECONDS = 180.0
CLOSE_TIMEOUT_SECONDS = 5.0
SNAPSHOT_MAX_TOKENS = 1200
SNAPSHOT_MAX_CHARS = SNAPSHOT_MAX_TOKENS * 4  # 4,800 chars (<=1,200 tokens)
DEFAULT_SNAPSHOT_MAX_ITEMS = 60
PLAYWRIGHT_PIN = "playwright>=1.40,<2"

_REF_TOKEN_RE = re.compile(r"^\s*\[?\s*(?:ref\s*=\s*)?(e\d+)\s*\]?\s*$", re.IGNORECASE)
_TRUTHY_VALUES = frozenset({"true", "1", "yes", "on", "checked"})

_HUMAN_GATE_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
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
)

_COLLECT_ARIA_ELEMENTS_JS = """(opts) => {
  const interactiveOnly = Boolean(opts && opts.interactive_only);
  const INTERACTIVE_TAGS = new Set(['a', 'button', 'input', 'select', 'textarea', 'summary']);
  const INTERACTIVE_ROLES = new Set([
    'button', 'link', 'textbox', 'searchbox', 'combobox', 'listbox', 'option',
    'checkbox', 'radio', 'switch', 'tab', 'menuitem', 'menuitemcheckbox',
    'menuitemradio', 'slider', 'spinbutton', 'treeitem'
  ]);
  const LANDMARK_ROLES = new Set([
    'heading', 'img', 'region', 'article', 'main', 'navigation', 'dialog',
    'alert', 'alertdialog', 'status', 'banner', 'contentinfo', 'list', 'table'
  ]);
  const inferRole = (el) => {
    const explicit = (el.getAttribute('role') || '').trim().toLowerCase();
    if (explicit) return explicit;
    const tag = el.tagName.toLowerCase();
    if (tag === 'a' && el.hasAttribute('href')) return 'link';
    if (tag === 'button' || tag === 'summary') return 'button';
    if (tag === 'select') return el.multiple ? 'listbox' : 'combobox';
    if (tag === 'textarea') return 'textbox';
    if (tag === 'input') {
      const t = (el.getAttribute('type') || 'text').toLowerCase();
      if (t === 'button' || t === 'submit' || t === 'reset' || t === 'image') return 'button';
      if (t === 'checkbox') return 'checkbox';
      if (t === 'radio') return 'radio';
      if (t === 'search') return 'searchbox';
      if (t === 'range') return 'slider';
      if (t === 'number') return 'spinbutton';
      if (t === 'file') return 'file_input';
      if (t === 'hidden') return '';
      return 'textbox';
    }
    if (/^h[1-6]$/.test(tag)) return 'heading';
    if (tag === 'img') return 'img';
    if (tag === 'nav') return 'navigation';
    if (tag === 'main') return 'main';
    if (tag === 'dialog') return 'dialog';
    if (tag === 'article') return 'article';
    if (tag === 'table') return 'table';
    return '';
  };
  const isVisible = (el) => {
    const style = window.getComputedStyle(el);
    if (!style || style.display === 'none' || style.visibility === 'hidden') return false;
    if (parseFloat(style.opacity || '1') === 0) return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  const getLabel = (el) => {
    const ariaLabel = el.getAttribute('aria-label');
    if (ariaLabel && ariaLabel.trim()) return ariaLabel.trim();
    const labelledBy = el.getAttribute('aria-labelledby');
    if (labelledBy) {
      const parts = labelledBy.split(/\\s+/).map(id => {
        const ref = document.getElementById(id);
        return ref ? (ref.innerText || ref.textContent || '').trim() : '';
      }).filter(Boolean);
      if (parts.length) return parts.join(' ');
    }
    if (el.id) {
      try {
        const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
        if (lbl && lbl.innerText) return lbl.innerText.trim();
      } catch (_) {}
    }
    const parentLabel = el.closest('label');
    if (parentLabel && parentLabel.innerText) return parentLabel.innerText.trim();
    const alt = el.getAttribute('alt');
    if (alt && alt.trim()) return alt.trim();
    const title = el.getAttribute('title');
    if (title && title.trim()) return title.trim();
    const placeholder = el.getAttribute('placeholder');
    if (placeholder && placeholder.trim()) return placeholder.trim();
    const tag = el.tagName.toLowerCase();
    if (tag === 'input' || tag === 'textarea') {
      const t = (el.getAttribute('type') || '').toLowerCase();
      if (t === 'button' || t === 'submit' || t === 'reset') {
        return (el.value || '').trim();
      }
      return (el.getAttribute('name') || '').trim();
    }
    return (el.innerText || el.textContent || '').trim();
  };
  const buildSelector = (el) => {
    if (el.id) {
      try { return `#${CSS.escape(el.id)}`; } catch (_) {}
    }
    const testId = el.getAttribute('data-testid');
    if (testId) return `[data-testid=${JSON.stringify(testId)}]`;
    const nameAttr = el.getAttribute('name');
    const tag = el.tagName.toLowerCase();
    if (nameAttr) return `${tag}[name=${JSON.stringify(nameAttr)}]`;
    const parts = [];
    let cur = el;
    let depth = 0;
    while (cur && cur.nodeType === 1 && depth < 5) {
      let part = cur.tagName.toLowerCase();
      const parent = cur.parentElement;
      if (parent) {
        const siblings = Array.from(parent.children).filter(s => s.tagName === cur.tagName);
        if (siblings.length > 1) {
          part += `:nth-of-type(${siblings.indexOf(cur) + 1})`;
        }
      }
      parts.unshift(part);
      cur = parent;
      depth += 1;
    }
    return parts.join(' > ');
  };

  const results = [];
  const all = document.querySelectorAll('a, button, input, select, textarea, summary, [role], h1, h2, h3, h4, img, nav, main, dialog, article, table');
  for (const el of all) {
    if (!isVisible(el)) continue;
    const tag = el.tagName.toLowerCase();
    const role = inferRole(el);
    if (!role) continue;
    const type = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : '';
    const interactive = INTERACTIVE_TAGS.has(tag) || INTERACTIVE_ROLES.has(role) || role === 'file_input';
    if (interactiveOnly && !interactive) continue;
    if (!interactive && !LANDMARK_ROLES.has(role)) continue;
    const name = getLabel(el).replace(/\\s+/g, ' ').slice(0, 120);
    const entry = {
      role: role,
      name: name,
      tag: tag,
      type: type,
      interactive: interactive,
      selector: buildSelector(el),
      href: tag === 'a' ? (el.getAttribute('href') || '').slice(0, 100) : '',
      value: (tag === 'input' || tag === 'textarea' || tag === 'select') && type !== 'password'
        ? String(el.value || '').slice(0, 60)
        : '',
      checked: typeof el.checked === 'boolean' && (type === 'checkbox' || type === 'radio')
        ? el.checked
        : null,
      disabled: Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true'),
      expanded: el.getAttribute('aria-expanded'),
      selected: el.getAttribute('aria-selected'),
    };
    results.push(entry);
  }
  return results;
}"""

_STATE: dict[str, Any] = {
    "pw": None,
    "browser": None,
    "context": None,
    "page": None,
    "tabs": [],
    "active_tab": 0,
    "last_activity": 0.0,
    "reaper_task": None,
    "child_pids": set(),
    "mode": None,
    "profile": "research",
    "driver": "playwright",
    "user_data_dir": "",
    "cdp_endpoint": "",
    "refs": {},
    "snapshot_elements": [],
    "generation_id": 0,
    "refs_stale": False,
    "console_errors": [],
    "network_errors": [],
    "console_listeners_attached": False,
    "action_trace": [],
    "last_screenshot_b64": "",
    "last_url": "",
    "last_title": "",
    "last_refs_preview": "",
    "webmcp_tools": [],
    "cdp_meta": {},
    "dom_failures": {},
    "last_dialog": None,
    "dialog_policy": {"accept": True, "prompt_text": None},
    "dialog_handler_attached": False,
}


def _clear_refs() -> None:
    _STATE["refs"] = {}
    _STATE["snapshot_elements"] = []
    _STATE["refs_stale"] = True
    _STATE["generation_id"] = int(_STATE.get("generation_id") or 0) + 1


def _ensure_console_network_listeners(page: Any) -> None:
    if _STATE.get("console_listeners_attached") or not hasattr(page, "on"):
        return

    def _on_console(msg: Any) -> None:
        mtype = str(getattr(msg, "type", "") or "").lower()
        if mtype in {"error", "warning"}:
            bucket = _STATE.setdefault("console_errors", [])
            bucket.append({
                "type": mtype,
                "text": str(getattr(msg, "text", "") or "")[:400],
                "ts": time.time(),
            })
            if len(bucket) > 100:
                del bucket[:-100]

    def _on_pageerror(err: Any) -> None:
        bucket = _STATE.setdefault("console_errors", [])
        bucket.append({"type": "pageerror", "text": str(err)[:400], "ts": time.time()})
        if len(bucket) > 100:
            del bucket[:-100]

    def _on_requestfailed(req: Any) -> None:
        bucket = _STATE.setdefault("network_errors", [])
        failure = getattr(req, "failure", "")
        bucket.append({
            "kind": "requestfailed",
            "url": str(getattr(req, "url", "") or "")[:300],
            "method": str(getattr(req, "method", "") or ""),
            "error": str(failure)[:200],
            "ts": time.time(),
        })
        if len(bucket) > 100:
            del bucket[:-100]

    def _on_response(resp: Any) -> None:
        status = int(getattr(resp, "status", 200) or 200)
        if status >= 400:
            bucket = _STATE.setdefault("network_errors", [])
            bucket.append({
                "kind": "http_error",
                "status": status,
                "url": str(getattr(resp, "url", "") or "")[:300],
                "ts": time.time(),
            })
            if len(bucket) > 100:
                del bucket[:-100]

    try:
        page.on("console", _on_console)
        page.on("pageerror", _on_pageerror)
        page.on("requestfailed", _on_requestfailed)
        page.on("response", _on_response)
        _STATE["console_listeners_attached"] = True
    except Exception:  # noqa: BLE001
        pass


def _record_action_trace(
    action: str,
    *,
    page: Any,
    entry: Optional[dict[str, Any]] = None,
    selector: str = "",
    value: Any = "",
    key: str = "",
    submit: bool = False,
) -> None:
    trace = _STATE.setdefault("action_trace", [])
    fp: dict[str, Any] = {}
    if entry:
        fp = {
            "role": str(entry.get("role") or ""),
            "name": str(entry.get("name") or ""),
            "aria_label": str(entry.get("aria_label") or ""),
            "placeholder": str(entry.get("placeholder") or ""),
            "tag": str(entry.get("tag") or ""),
            "text_snippet": str(entry.get("text_snippet") or ""),
            "parent_role": str(entry.get("parent_role") or ""),
        }
    trace.append({
        "action": action,
        "url": str(getattr(page, "url", "") or ""),
        "css_selector": str((entry or {}).get("selector") or selector or ""),
        "a11y_fingerprint": fp,
        "value": value,
        "key": key,
        "submit": submit,
        "ts": time.time(),
    })
    if len(trace) > 100:
        del trace[:-100]


def _get_cdp_endpoint() -> Optional[str]:
    env_cdp = os.environ.get("JARVIS_PLAYWRIGHT_CDP_ENDPOINT", "").strip()
    if env_cdp:
        return env_cdp
    return str(_STATE.get("cdp_endpoint") or "").strip() or None


def _get_user_data_dir() -> Optional[str]:
    env_dir = os.environ.get("JARVIS_PLAYWRIGHT_USER_DATA_DIR", "").strip()
    if env_dir:
        return env_dir
    return str(_STATE.get("user_data_dir") or "").strip() or None


def _resolve_browser_headless(explicit: Optional[bool] = None) -> bool:
    """Resolve headless mode: visible on Windows desktop by default, headless in pytest/CI."""
    if explicit is not None:
        return bool(explicit)
    env_hl = os.environ.get("JARVIS_BROWSER_HEADLESS", "").strip().lower()
    if env_hl in {"1", "true", "yes"}:
        return True
    if env_hl in {"0", "false", "no"}:
        return False
    if "pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST"):
        return True
    if sys.platform != "win32" and not os.environ.get("DISPLAY"):
        return True
    try:
        import yaml
        from jarvis_one.platform.paths import CONFIG_DIR

        cfg_p = CONFIG_DIR / "jarvis.yaml"
        if cfg_p.is_file():
            data = yaml.safe_load(cfg_p.read_text(encoding="utf-8")) or {}
            b = data.get("browser") or {}
            if isinstance(b, dict) and "headless" in b:
                return bool(b["headless"])
    except Exception:  # noqa: BLE001
        pass
    return False


def _get_session_mode() -> str:
    explicit = str(_STATE.get("mode") or "").strip().lower()
    if explicit in BROWSER_SESSION_MODES:
        return explicit
    if _get_cdp_endpoint():
        return "cdp_attach"
    if _get_user_data_dir():
        return "persistent"
    return "isolated"


def _get_idle_timeout_seconds(override: Optional[float] = None) -> float:
    if override is not None:
        return max(0.01, float(override))
    raw = os.environ.get("JARVIS_PLAYWRIGHT_IDLE_TIMEOUT_S", "").strip()
    if raw:
        try:
            val = float(raw)
            if val > 0:
                return val
        except ValueError:
            pass
    return DEFAULT_IDLE_TIMEOUT_SECONDS


def _touch_activity() -> float:
    now = time.monotonic()
    _STATE["last_activity"] = now
    return now


def _has_active_browser() -> bool:
    return any(_STATE.get(key) is not None for key in ("browser", "context", "page", "pw"))


def _snapshot_child_pids() -> set[int]:
    """Return PIDs of all current descendant processes of this worker."""
    try:
        import psutil

        proc = psutil.Process(os.getpid())
        return {child.pid for child in proc.children(recursive=True) if child.pid != os.getpid()}
    except Exception:  # noqa: BLE001
        return set()


def _extract_object_pids(*objs: Any) -> set[int]:
    pids: set[int] = set()
    self_pid = os.getpid()
    for obj in objs:
        if obj is None:
            continue
        for attr in ("pid", "process_id"):
            val = getattr(obj, attr, None)
            if isinstance(val, int) and val > 0 and val != self_pid:
                pids.add(val)
        proc = getattr(obj, "process", None)
        if proc is not None:
            val = getattr(proc, "pid", None)
            if isinstance(val, int) and val > 0 and val != self_pid:
                pids.add(val)
        try:
            transport_proc = obj._impl_obj._connection._transport._proc  # noqa: SLF001
            val = getattr(transport_proc, "pid", None)
            if isinstance(val, int) and val > 0 and val != self_pid:
                pids.add(val)
        except Exception:  # noqa: BLE001
            pass
    return pids


def _sweep_orphan_pids(pids: Optional[set[int]] = None) -> list[int]:
    """Terminate and reap any leftover child Chromium / Playwright driver PIDs."""
    target_pids = {
        int(pid)
        for pid in (pids if pids is not None else (_STATE.get("child_pids") or ()))
        if isinstance(pid, int) and pid > 0 and pid != os.getpid()
    }
    _STATE["child_pids"] = set()
    if not target_pids:
        return []

    swept: list[int] = []
    try:
        import psutil

        procs_by_pid: dict[int, Any] = {}
        for pid in target_pids:
            try:
                proc = psutil.Process(pid)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            procs_by_pid[proc.pid] = proc
            try:
                for child in proc.children(recursive=True):
                    if child.pid != os.getpid():
                        procs_by_pid[child.pid] = child
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

        if not procs_by_pid:
            return []

        targets = list(procs_by_pid.values())
        for proc in targets:
            try:
                proc.terminate()
                swept.append(proc.pid)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

        _, alive = psutil.wait_procs(targets, timeout=0.5)
        for proc in alive:
            try:
                proc.kill()
                if proc.pid not in swept:
                    swept.append(proc.pid)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        return sorted(set(swept))
    except ImportError:
        for pid in sorted(target_pids):
            try:
                os.kill(pid, signal.SIGTERM)
                swept.append(pid)
            except OSError:
                pass
        return swept


async def _idle_reaper_loop(
    idle_timeout: Optional[float] = None,
    check_interval: Optional[float] = None,
) -> None:
    timeout = _get_idle_timeout_seconds(idle_timeout)
    interval = (
        max(0.01, float(check_interval))
        if check_interval is not None
        else min(5.0, max(0.05, timeout / 4.0))
    )
    try:
        while True:
            await asyncio.sleep(interval)
            if not _has_active_browser():
                continue
            last_activity = float(_STATE.get("last_activity") or 0.0)
            if last_activity <= 0.0:
                continue
            if (time.monotonic() - last_activity) >= timeout:
                await _close_browser()
    except asyncio.CancelledError:
        return


def ensure_idle_reaper(
    idle_timeout: Optional[float] = None,
    check_interval: Optional[float] = None,
) -> Optional[asyncio.Task[Any]]:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    existing = _STATE.get("reaper_task")
    if isinstance(existing, asyncio.Task) and not existing.done() and existing.get_loop() is loop:
        return existing
    task = loop.create_task(_idle_reaper_loop(idle_timeout=idle_timeout, check_interval=check_interval))
    _STATE["reaper_task"] = task
    return task


def _validate_browser_url(url: str) -> Optional[str]:
    raw = str(url or "").strip()
    if not raw:
        return None
    parsed = urlparse(raw)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return f"disallowed URL scheme or invalid URL: {parsed.scheme or '<empty>'} (only http/https allowed)"
    return None


def detect_human_gate(url: str = "", title: str = "", text: str = "") -> Optional[dict[str, Any]]:
    """Detect CAPTCHA, Cloudflare/Turnstile, or 2FA/OTP gates for human handoff.

    Never attempts to solve or bypass any gate. Returns ``None`` when no gate
    is detected, otherwise a structured dict with ``status: "awaiting_human_browser"``
    and a user-facing ``human_handoff_message``.
    """
    combined = "\n".join(str(part or "") for part in (url, title, text[:6000]))
    if not combined.strip():
        return None
    display_url = str(url or "").strip() or "current page"
    for kind, reason, pattern in _HUMAN_GATE_PATTERNS:
        if pattern.search(combined):
            return {
                "kind": kind,
                "reason": reason,
                "status": "awaiting_human_browser",
                "human_handoff_message": f"Manual CAPTCHA/2FA needed on {display_url} — complete it and resume",
            }
    return None


def _normalize_ref(ref: str) -> Optional[str]:
    match = _REF_TOKEN_RE.match(str(ref or ""))
    return match.group(1).lower() if match else None


def _format_ref_line(entry: dict[str, Any]) -> str:
    ref = str(entry.get("ref") or "")
    role = str(entry.get("role") or entry.get("tag") or "element")
    name = str(entry.get("name") or "").replace("\n", " ").replace('"', "'").strip()
    if len(name) > 80:
        name = name[:77] + "..."
    parts = [f"[ref={ref}]", role]
    if name:
        parts.append(f'"{name}"')
    flags: list[str] = []
    if entry.get("visible") is True:
        flags.append("visible")
    if entry.get("checked") is True:
        flags.append("checked")
    if entry.get("disabled") is True:
        flags.append("disabled")
    if str(entry.get("expanded") or "").lower() == "true":
        flags.append("expanded")
    if str(entry.get("selected") or "").lower() == "true":
        flags.append("selected")
    if flags:
        parts.append(f"({','.join(flags)})")
    opts_cnt = entry.get("options_count")
    if isinstance(opts_cnt, int) and opts_cnt > 0:
        parts.append(f"options={opts_cnt}")
    val = str(entry.get("value") or "").replace("\n", " ").strip()
    if val and role in {"textbox", "searchbox", "combobox", "spinbutton", "slider", "select", "date"}:
        short_val = val[:30] + "..." if len(val) > 30 else val
        parts.append(f'value="{short_val}"')
    return " ".join(parts)


def _format_wrapped_refs(
    lines: list[str],
    *,
    source: str,
    max_chars: int = SNAPSHOT_MAX_CHARS,
) -> tuple[str, int, bool]:
    """Wrap formatted ref lines inside ``<untrusted_reference_data>`` hard-capped to ``max_chars``."""
    safe_source = source or "browser"
    empty_wrapped = wrap_untrusted_reference("", source=safe_source)
    # +2 accounts for newlines around non-empty body.
    overhead = len(empty_wrapped) + 2
    budget = max(0, max_chars - overhead)

    chosen: list[str] = []
    used = 0
    truncated = False
    for line in lines:
        extra = len(line) if not chosen else len(line) + 1
        if used + extra > budget:
            if not chosen and budget > 3:
                chosen.append(line[: budget - 3] + "...")
                truncated = True
            else:
                truncated = True
            break
        chosen.append(line)
        used += extra

    body = "\n".join(chosen)
    wrapped = wrap_untrusted_reference(body, source=safe_source)
    if len(wrapped) > max_chars:
        # Defensive clamp in case sanitization changed length slightly.
        excess = len(wrapped) - max_chars
        trimmed_body = body[: max(0, len(body) - excess - 3)].rstrip()
        if trimmed_body and len(trimmed_body) < len(body):
            trimmed_body = f"{trimmed_body}..."
        wrapped = wrap_untrusted_reference(trimmed_body, source=safe_source)
        truncated = True
    return wrapped, len(chosen), truncated


_PRIORITY_ROLES = frozenset({
    "textbox", "input", "checkbox", "radio", "combobox", "select",
    "button", "submit", "heading", "table", "article", "main", "searchbox",
})
_PRIORITY_TAGS = frozenset({"input", "textarea", "select", "button", "table", "h1", "h2", "h3", "main", "article"})
_NAV_CHROME_NAMES = frozenset({"about", "privacy", "terms", "contact", "help", "faq", "menu", "skip to content", "home"})


_DOWNLOAD_HINT_RE = re.compile(r"(?:\.exe|\.msi|\.zip|\.tar\.gz|\bdownload\b|\binsiders\b|\binstaller\b)", re.I)


def _prioritize_snapshot_elements(elements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Prioritize primary content (forms, inputs, buttons, tables, headings, download links) over header/footer nav links."""
    def _rank(el: dict[str, Any]) -> int:
        role = str(el.get("role") or "").lower()
        tag = str(el.get("tag") or "").lower()
        sel = str(el.get("selector") or "").lower()
        name = str(el.get("name") or "").strip().lower()
        href = str(el.get("href") or "").strip().lower()
        if role in _PRIORITY_ROLES or tag in _PRIORITY_TAGS:
            return 0
        if (role == "link" or tag == "a") and (_DOWNLOAD_HINT_RE.search(href) or _DOWNLOAD_HINT_RE.search(name)):
            return 0
        if "score" in sel or "subtext" in sel or "points" in name:
            return 0
        if "nav" in sel or "header" in sel or "footer" in sel or name in _NAV_CHROME_NAMES:
            return 2
        return 1

    return [el for _, el in sorted(enumerate(elements), key=lambda pair: (_rank(pair[1]), pair[0]))]


def _register_elements(elements: list[dict[str, Any]], page: Any) -> list[dict[str, Any]]:
    refs: dict[str, dict[str, Any]] = {}
    registered: list[dict[str, Any]] = []
    for idx, raw in enumerate(elements, start=1):
        ref_id = f"e{idx}"
        entry = dict(raw)
        entry["ref"] = ref_id
        locator = None
        selector = str(entry.get("selector") or "").strip()
        role = str(entry.get("role") or "").strip()
        name = str(entry.get("name") or "").strip()
        if selector and hasattr(page, "locator"):
            try:
                loc_group = page.locator(selector)
                locator = getattr(loc_group, "first", loc_group)
            except Exception:  # noqa: BLE001
                locator = None
        elif role and name and hasattr(page, "get_by_role"):
            try:
                loc_group = page.get_by_role(role, name=name)
                locator = getattr(loc_group, "first", loc_group)
            except Exception:  # noqa: BLE001
                locator = None
        entry["locator"] = locator
        refs[ref_id] = entry
        registered.append(entry)
    _STATE["refs"] = refs
    _STATE["snapshot_elements"] = registered
    return registered


async def _collect_page_elements(page: Any, *, interactive_only: bool) -> list[dict[str, Any]]:
    elems: list[dict[str, Any]] = []
    try:
        elements, cdp_meta = await collect_3source_cdp_elements(page, interactive_only=interactive_only)
        _STATE["cdp_meta"] = cdp_meta
        if elements:
            elems = elements
    except Exception:  # noqa: BLE001
        pass
    if not elems:
        raw = await page.evaluate(_COLLECT_ARIA_ELEMENTS_JS, {"interactive_only": bool(interactive_only)})
        if isinstance(raw, list):
            elems = [dict(item) for item in raw if isinstance(item, dict)]
    if interactive_only and elems:
        vis = [e for e in elems if e.get("visible") is not False]
        if vis:
            elems = vis
    return elems


def _resolve_target_locator(
    page: Any,
    *,
    ref: Any = None,
    selector: Any = None,
) -> tuple[Any, Optional[dict[str, Any]], Optional[str]]:
    raw_ref = str(ref or "").strip()
    raw_selector = str(selector or "").strip()
    if raw_ref:
        ref_id = _normalize_ref(raw_ref)
        if not ref_id:
            return None, None, f"invalid ref format: {raw_ref!r} (expected e.g. 'e1')"
        refs = _STATE.get("refs") or {}
        entry = refs.get(ref_id)
        if entry is None:
            return None, None, f"unknown ref {ref_id!r}; call browser_snapshot or browser_find first"
        loc = entry.get("locator")
        if loc is not None:
            return loc, entry, None
        entry_selector = str(entry.get("selector") or "").strip()
        if entry_selector:
            loc_group = page.locator(entry_selector)
            return getattr(loc_group, "first", loc_group), entry, None
        role = str(entry.get("role") or "").strip()
        name = str(entry.get("name") or "").strip()
        if role and hasattr(page, "get_by_role"):
            kwargs = {"name": name} if name else {}
            loc_group = page.get_by_role(role, **kwargs)
            return getattr(loc_group, "first", loc_group), entry, None
        return None, entry, f"ref {ref_id!r} has no resolvable locator"
    if raw_selector:
        loc_group = page.locator(raw_selector)
        return getattr(loc_group, "first", loc_group), None, None
    return None, None, "ref or selector is required"


def _ensure_dialog_handler(page: Any) -> None:
    if _STATE.get("dialog_handler_attached"):
        return
    if not hasattr(page, "on"):
        return

    async def _on_dialog(dialog: Any) -> None:
        policy = dict(_STATE.get("dialog_policy") or {"accept": True, "prompt_text": None})
        accept = bool(policy.get("accept", True))
        prompt_text = policy.get("prompt_text")
        info = {
            "type": str(getattr(dialog, "type", "") or ""),
            "message": str(getattr(dialog, "message", "") or ""),
            "default_value": str(getattr(dialog, "default_value", "") or ""),
            "accepted": accept,
            "prompt_text": prompt_text,
            "timestamp": time.time(),
        }
        _STATE["last_dialog"] = info
        try:
            if accept:
                if prompt_text is not None:
                    await dialog.accept(str(prompt_text))
                else:
                    await dialog.accept()
            else:
                await dialog.dismiss()
        except Exception:  # noqa: BLE001
            pass

    page.on("dialog", _on_dialog)
    _STATE["dialog_handler_attached"] = True


def _resolve_download_path(dest_path: str, suggested_filename: str) -> tuple[Optional[Path], Optional[str]]:
    downloads_dir = (DATA_DIR / "downloads").resolve()
    downloads_dir.mkdir(parents=True, exist_ok=True)
    raw = str(dest_path or "").strip()
    if not raw:
        safe_name = Path(suggested_filename or "download.bin").name or "download.bin"
        if safe_name in {".", ".."}:
            safe_name = "download.bin"
        target = (downloads_dir / safe_name).resolve()
        try:
            target.relative_to(downloads_dir)
        except ValueError:
            return None, f"invalid download filename: {suggested_filename!r}"
        return target, None

    cand = Path(raw)
    if cand.is_absolute():
        target = cand.resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        return target, None
    target = (downloads_dir / cand).resolve()
    try:
        target.relative_to(downloads_dir)
    except ValueError:
        return None, f"relative download dest_path must reside inside {downloads_dir}"
    target.parent.mkdir(parents=True, exist_ok=True)
    return target, None


async def _ensure_page(
    width: int = 1280,
    height: int = 800,
    *,
    resize_existing: bool = True,
    profile: Optional[str] = None,
    stealth: bool = True,
    cdp_url: Optional[str] = None,
    block_heavy_resources: Optional[bool] = None,
) -> tuple[Any, Optional[str]]:
    requested_profile = str(profile or _STATE.get("profile") or "research").strip().lower()
    existing = _STATE.get("page")
    if existing is not None and (profile is None or requested_profile == _STATE.get("profile")):
        try:
            is_closed = existing.is_closed() if hasattr(existing, "is_closed") else False
            if not is_closed:
                if resize_existing and hasattr(existing, "set_viewport_size"):
                    await existing.set_viewport_size({"width": width, "height": height})
                return existing, None
        except Exception:  # noqa: BLE001
            pass
        await _close_browser()
    elif existing is not None and profile is not None and requested_profile != _STATE.get("profile"):
        await _close_browser()

    cleanup_stale_daemon_lock()
    try:
        async_pw_fn, driver_name = get_async_playwright(stealth=stealth)
    except Exception as exc:  # noqa: BLE001
        return None, f"playwright package unavailable: {exc}"

    prof_cfg = resolve_profile_config(
        profile=requested_profile if profile is not None else None,
        cdp_url=cdp_url,
        block_heavy_resources=block_heavy_resources,
    )
    mode = _get_session_mode()
    if profile is not None:
        mode = prof_cfg["mode"]
    cdp_endpoint = prof_cfg["cdp_url"] or _get_cdp_endpoint()
    user_data_dir = prof_cfg["user_data_dir"] or _get_user_data_dir()

    daemon = get_browser_daemon()
    daemon.active_profile = prof_cfg["profile"]
    daemon.active_driver = driver_name
    daemon.stealth_enabled = bool(stealth)

    if mode == "cdp_attach":
        if not cdp_endpoint:
            return None, "cdp_attach mode requires JARVIS_PLAYWRIGHT_CDP_ENDPOINT or --cdp-endpoint"
        try:
            validated_endpoint = validate_cdp_endpoint(cdp_endpoint)
        except ValueError as exc:
            return None, str(exc)
        try:
            pw = await async_pw_fn().start()
            browser = await pw.chromium.connect_over_cdp(validated_endpoint)
            contexts = list(getattr(browser, "contexts", None) or [])
            context = contexts[0] if contexts else await browser.new_context(viewport={"width": width, "height": height})
            pages = list(getattr(context, "pages", None) or [])
            page = pages[0] if pages else await context.new_page()
            _STATE["pw"] = pw
            _STATE["browser"] = browser
            _STATE["context"] = context
            _STATE["page"] = page
            _STATE["tabs"] = pages if pages else [page]
            _STATE["active_tab"] = 0
            _STATE["mode"] = "cdp_attach"
            _STATE["profile"] = prof_cfg["profile"]
            _STATE["driver"] = driver_name
            _STATE["cdp_endpoint"] = validated_endpoint
            # Never track or sweep user browser PIDs in cdp_attach mode.
            _STATE["child_pids"] = set()
            _STATE["dialog_handler_attached"] = False
            _STATE["console_listeners_attached"] = False
            _ensure_console_network_listeners(page)
            _clear_refs()
            _touch_activity()
            ensure_idle_reaper()
            return page, None
        except Exception as exc:  # noqa: BLE001
            return None, f"could not attach to CDP endpoint {validated_endpoint}: {exc}"

    before_pids = _snapshot_child_pids()
    try:
        pw = await async_pw_fn().start()
        browser = None
        context = None
        last_err: Optional[Exception] = None
        if mode == "persistent" and user_data_dir:
            Path(user_data_dir).mkdir(parents=True, exist_ok=True)
            for channel in ("chrome", "msedge", None):
                try:
                    kwargs_p = build_launch_kwargs(
                        stealth=stealth,
                        driver=driver_name,
                        headless=_resolve_browser_headless(),
                        channel=channel,
                        width=width,
                        height=height,
                        persistent=True,
                    )
                    context = await pw.chromium.launch_persistent_context(user_data_dir, **kwargs_p)
                    break
                except Exception as exc:  # noqa: BLE001
                    last_err = exc
                    continue
            if context is None:
                startup_failed = False
                try:
                    await asyncio.wait_for(pw.stop(), timeout=CLOSE_TIMEOUT_SECONDS)
                except Exception:  # noqa: BLE001
                    startup_failed = True
                finally:
                    if startup_failed:
                        _sweep_orphan_pids((_snapshot_child_pids() - before_pids) | _extract_object_pids(pw))
                return None, f"could not launch persistent Chromium context: {last_err}"
            page = context.pages[0] if getattr(context, "pages", None) else await context.new_page()
            resolved_mode = "persistent"
        else:
            for channel in ("chrome", "msedge", None):
                try:
                    kwargs = build_launch_kwargs(
                        stealth=stealth,
                        driver=driver_name,
                        headless=_resolve_browser_headless(),
                        channel=channel,
                        width=width,
                        height=height,
                        persistent=False,
                    )
                    browser = await pw.chromium.launch(**kwargs)
                    break
                except Exception as exc:  # noqa: BLE001
                    last_err = exc
                    continue
            if browser is None:
                startup_failed = False
                try:
                    await asyncio.wait_for(pw.stop(), timeout=CLOSE_TIMEOUT_SECONDS)
                except Exception:  # noqa: BLE001
                    startup_failed = True
                finally:
                    if startup_failed:
                        _sweep_orphan_pids((_snapshot_child_pids() - before_pids) | _extract_object_pids(pw))
                return None, f"could not launch Chromium/Chrome/Edge: {last_err}"
            try:
                if hasattr(browser, "new_context"):
                    context = await browser.new_context(viewport={"width": width, "height": height})
                    if prof_cfg["profile"] == "research" and prof_cfg["block_heavy_resources"]:
                        await attach_research_route_filter(context)
                    page = await context.new_page()
                else:
                    page = await browser.new_page(viewport={"width": width, "height": height})
            except Exception as exc:  # noqa: BLE001
                cleanup_failed = False
                try:
                    for handle, method in ((browser, "close"), (pw, "stop")):
                        try:
                            await asyncio.wait_for(getattr(handle, method)(), timeout=CLOSE_TIMEOUT_SECONDS)
                        except Exception:  # noqa: BLE001
                            cleanup_failed = True
                finally:
                    if cleanup_failed:
                        _sweep_orphan_pids((_snapshot_child_pids() - before_pids) | _extract_object_pids(pw, browser))
                return None, f"could not open browser page: {exc}"
            resolved_mode = "isolated"
        after_pids = _snapshot_child_pids()
        tracked = set(_STATE.get("child_pids") or ())
        tracked.update(after_pids - before_pids)
        tracked.update(_extract_object_pids(pw, browser, context, page))
        if tracked:
            primary_pid = sorted(tracked)[0]
            write_daemon_lock(primary_pid, profile=prof_cfg["profile"], driver=driver_name)
        _STATE["pw"] = pw
        _STATE["browser"] = browser
        _STATE["context"] = context
        _STATE["page"] = page
        _STATE["tabs"] = [page]
        _STATE["active_tab"] = 0
        _STATE["mode"] = resolved_mode
        _STATE["profile"] = prof_cfg["profile"]
        _STATE["driver"] = driver_name
        _STATE["child_pids"] = tracked
        _STATE["dialog_handler_attached"] = False
        _STATE["console_listeners_attached"] = False
        _ensure_console_network_listeners(page)
        _clear_refs()
        _touch_activity()
        ensure_idle_reaper()
        return page, None
    except Exception as exc:  # noqa: BLE001
        return None, f"browser startup failed: {exc}"


async def _close_browser(close_timeout: float = CLOSE_TIMEOUT_SECONDS) -> dict[str, Any]:
    mode = _get_session_mode()
    page = _STATE.pop("page", None)
    browser = _STATE.pop("browser", None)
    context = _STATE.pop("context", None)
    pw = _STATE.pop("pw", None)
    reaper_task = _STATE.get("reaper_task")
    tracked_pids = set(_STATE.get("child_pids") or ())
    if mode != "cdp_attach":
        tracked_pids.update(_extract_object_pids(pw, browser, context, page))

    _STATE.update({
        "pw": None,
        "browser": None,
        "context": None,
        "page": None,
        "tabs": [],
        "active_tab": 0,
        "reaper_task": reaper_task,
        "child_pids": set(),
        "refs": {},
        "snapshot_elements": [],
        "last_dialog": None,
        "dialog_handler_attached": False,
    })

    # CRITICAL: In cdp_attach mode, ONLY disconnect Playwright (pw.stop()).
    # NEVER call browser.close(), context.close(), page.close(), or sweep PIDs.
    if mode == "cdp_attach":
        timed_out = False
        if pw is not None:
            stop_fn = getattr(pw, "stop", None)
            if stop_fn is not None:
                try:
                    await asyncio.wait_for(stop_fn(), timeout=close_timeout)
                except asyncio.TimeoutError:
                    timed_out = True
                except Exception:  # noqa: BLE001
                    pass
        return {
            "ok": True,
            "closed": True,
            "disconnected": True,
            "mode": "cdp_attach",
            "timed_out": timed_out,
            "swept_pids": [],
        }

    close_failed = False
    timed_out = False
    swept_pids: list[int] = []
    try:
        for handle, method in ((page, "close"), (context, "close"), (browser, "close"), (pw, "stop")):
            if handle is None:
                continue
            fn = getattr(handle, method, None)
            if fn is None:
                continue
            try:
                await asyncio.wait_for(fn(), timeout=close_timeout)
            except asyncio.TimeoutError:
                close_failed = True
                timed_out = True
            except Exception:  # noqa: BLE001
                close_failed = True
    finally:
        if close_failed and tracked_pids:
            swept_pids = _sweep_orphan_pids(tracked_pids)
    clear_daemon_lock()
    _STATE["console_listeners_attached"] = False
    _STATE["cdp_session"] = None
    _STATE["cdp_session_page"] = None
    return {
        "ok": True,
        "closed": True,
        "timed_out": timed_out,
        "swept_pids": swept_pids,
    }


async def _do_navigate(page: Any, url: str, args: dict[str, Any]) -> tuple[Optional[Any], Optional[dict[str, Any]]]:
    url_err = _validate_browser_url(url)
    if url_err:
        return None, {"ok": False, "error": url_err}
    wait_until = str(args.get("wait_until") or "domcontentloaded")
    try:
        timeout_ms = max(250, min(int(args.get("timeout_ms") or 25_000), 300_000))
    except (TypeError, ValueError):
        return None, {"ok": False, "error": "timeout_ms must be an integer"}
    try:
        _clear_refs()
        try:
            response = await page.goto(url, wait_until=wait_until, timeout=timeout_ms)
        except Exception as first_exc:  # noqa: BLE001
            msg = str(first_exc)
            if any(tok in msg for tok in ("ERR_NAME_NOT_RESOLVED", "ERR_CONNECTION_RESET", "ERR_NETWORK_CHANGED")):
                await asyncio.sleep(0.75)
                response = await page.goto(url, wait_until=wait_until, timeout=timeout_ms)
            else:
                raise
        return response, None
    except Exception as exc:  # noqa: BLE001
        await _close_browser()
        return None, {
            "ok": False,
            "error": f"page navigation failed: {type(exc).__name__}: {exc}",
            "timeout": "TimeoutError" in type(exc).__name__,
        }


async def _build_navigation_summary(page: Any, response: Any) -> dict[str, Any]:
    title = await page.title()
    text = await page.inner_text("body")
    raw_status = getattr(response, "status", None) if response is not None else None
    status_code = raw_status() if callable(raw_status) else raw_status
    result: dict[str, Any] = {
        "ok": True,
        "url": page.url,
        "title": title,
        "excerpt": str(text or "").strip()[:2500],
        "status_code": status_code,
    }
    if status_code in {403, 404, 429}:
        result["ok"] = False
        result["error"] = f"HTTP {status_code} returned by target page"
    gate = detect_human_gate(str(page.url or ""), str(title or ""), str(text or ""))
    if gate is not None:
        result["status"] = gate["status"]
        result["human_handoff_message"] = gate["human_handoff_message"]
        result["human_gate"] = gate["kind"]
        result["requires_user_action"] = True
        result["challenge"] = "CAPTCHA or login wall detected; pause and ask the user to complete it"
    else:
        try:
            challenge = await page.evaluate(
                """() => {
                    const pw = document.querySelector('input[type=password]');
                    const html = (document.documentElement?.innerText || '').toLowerCase();
                    const challenge = /captcha|verify you are human|security challenge|sign in|log in/.test(html);
                    return {password_field: !!pw, captcha_text: challenge};
                }"""
            )
        except Exception:  # noqa: BLE001
            challenge = {}
        if challenge and (challenge.get("password_field") or challenge.get("captcha_text")):
            result["requires_user_action"] = True
            result["challenge"] = "CAPTCHA or login wall detected; pause and ask the user to complete it"
    return result


async def _handle_tabs(args: dict[str, Any]) -> dict[str, Any]:
    action = str(args.get("action") or "list").strip().lower()
    if action == "list":
        tabs = list(_STATE.get("tabs") or [])
        active = int(_STATE.get("active_tab") or 0)
        entries: list[dict[str, Any]] = []
        for idx, tab in enumerate(tabs):
            if getattr(tab, "is_closed", lambda: False)():
                continue
            title = ""
            try:
                if hasattr(tab, "title"):
                    title = str(await tab.title() or "")
            except Exception:  # noqa: BLE001
                title = ""
            entries.append({
                "index": idx,
                "url": str(getattr(tab, "url", "") or ""),
                "title": title,
                "active": idx == active,
            })
        return {"ok": True, "action": "list", "tabs": entries, "count": len(entries), "active_tab": active}

    if action == "new":
        page, err = await _ensure_page(
            width=max(320, min(int(args.get("width") or 1280), 3840)),
            height=max(240, min(int(args.get("height") or 800), 2160)),
        )
        if page is None:
            return {"ok": False, "available": False, "error": err}
        context = _STATE.get("context")
        browser = _STATE.get("browser")
        try:
            tab = await context.new_page() if context is not None else await browser.new_page()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"could not create tab: {type(exc).__name__}: {exc}"}
        tabs = list(_STATE.get("tabs") or [])
        tabs.append(tab)
        _STATE["tabs"] = tabs
        _STATE["active_tab"] = len(tabs) - 1
        _STATE["page"] = tab
        _STATE["dialog_handler_attached"] = False
        _clear_refs()
        url = str(args.get("url") or "").strip()
        if url:
            url_err = _validate_browser_url(url)
            if url_err:
                return {"ok": False, "error": url_err}
            await tab.goto(
                url,
                wait_until=str(args.get("wait_until") or "domcontentloaded"),
                timeout=max(250, min(int(args.get("timeout_ms") or 25_000), 300_000)),
            )
        return {
            "ok": True,
            "action": "new",
            "tab": len(tabs) - 1,
            "tabs": len(tabs),
            "url": getattr(tab, "url", url),
        }

    if action == "select":
        try:
            index = int(args.get("index"))
        except (TypeError, ValueError):
            return {"ok": False, "error": "index must be an integer"}
        tabs = list(_STATE.get("tabs") or [])
        if index < 0 or index >= len(tabs):
            return {"ok": False, "error": f"tab index out of range: {index}"}
        tab = tabs[index]
        if getattr(tab, "is_closed", lambda: False)():
            return {"ok": False, "error": f"tab is closed: {index}"}
        _STATE["active_tab"] = index
        _STATE["page"] = tab
        _STATE["dialog_handler_attached"] = False
        _clear_refs()
        title = ""
        try:
            title = str(await tab.title() or "")
        except Exception:  # noqa: BLE001
            title = ""
        return {
            "ok": True,
            "action": "select",
            "tab": index,
            "tabs": len(tabs),
            "url": str(getattr(tab, "url", "") or ""),
            "title": title,
        }

    if action == "close":
        tabs = list(_STATE.get("tabs") or [])
        if not tabs:
            return {"ok": False, "error": "no open tabs"}
        raw_index = args.get("index")
        if raw_index is None:
            index = int(_STATE.get("active_tab") or 0)
        else:
            try:
                index = int(raw_index)
            except (TypeError, ValueError):
                return {"ok": False, "error": "index must be an integer"}
        if index < 0 or index >= len(tabs):
            return {"ok": False, "error": f"tab index out of range: {index}"}
        tab = tabs.pop(index)
        try:
            if hasattr(tab, "close") and not getattr(tab, "is_closed", lambda: False)():
                await tab.close()
        except Exception:  # noqa: BLE001
            pass
        _clear_refs()
        _STATE["tabs"] = tabs
        _STATE["dialog_handler_attached"] = False
        if tabs:
            new_active = min(max(0, int(_STATE.get("active_tab") or 0)), len(tabs) - 1)
            if index < int(_STATE.get("active_tab") or 0):
                new_active = max(0, int(_STATE.get("active_tab") or 0) - 1)
            _STATE["active_tab"] = new_active
            _STATE["page"] = tabs[new_active]
        else:
            _STATE["active_tab"] = 0
            _STATE["page"] = None
        return {
            "ok": True,
            "action": "close",
            "closed_index": index,
            "tabs": len(tabs),
            "active_tab": _STATE["active_tab"] if tabs else None,
        }

    return {"ok": False, "error": f"unsupported browser_tabs action: {action!r} (expected list|new|select|close)"}


async def _vision_ground_xy(page: Any, query: str) -> tuple[Optional[tuple[float, float]], Optional[str]]:
    """Optional fallback grounding helper using vision_grounder when coordinates are omitted."""
    try:
        import numpy as np  # noqa: PLC0415
        from PIL import Image  # noqa: PLC0415
        import io  # noqa: PLC0415
        from jarvis_one.desktop.vision_grounder import GroundCascade  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        return None, f"vision grounding unavailable: {exc}"
    try:
        png = await page.screenshot()
        img = Image.open(io.BytesIO(png)).convert("RGB")
        arr = np.asarray(img)
        h, w = arr.shape[:2]
        cascade = GroundCascade()
        res = cascade.ground(arr, query)
        if not getattr(res, "ok", False) or getattr(res, "point_norm", None) is None:
            return None, f"vision grounding could not locate {query!r}"
        nx, ny = res.point_norm
        return (float(nx) * w, float(ny) * h), None
    except Exception as exc:  # noqa: BLE001
        return None, f"vision grounding failed: {exc}"


async def handle_browser_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    _touch_activity()
    if name == "browser_close":
        return await _close_browser()
    ensure_idle_reaper()
    if name == "browser_new_tab":
        res = await _handle_tabs({**args, "action": "new"})
        res.pop("action", None)
        return res
    if name == "browser_select_tab":
        res = await _handle_tabs({**args, "action": "select"})
        res.pop("action", None)
        return res
    if name == "browser_tabs":
        return await _handle_tabs(args)

    has_explicit_vp = ("width" in args and args.get("width") is not None) or (
        "height" in args and args.get("height") is not None
    )
    try:
        width = max(320, min(int(args.get("width") or 1280), 3840))
        height = max(240, min(int(args.get("height") or 800), 2160))
    except (TypeError, ValueError):
        return {"ok": False, "error": "width and height must be integers"}
    page, err = await _ensure_page(
        width=width,
        height=height,
        resize_existing=has_explicit_vp,
        profile=args.get("profile"),
        stealth=bool(args.get("stealth", True)),
        cdp_url=args.get("cdp_url"),
        block_heavy_resources=args.get("block_heavy_resources"),
    )
    if page is None:
        return {"ok": False, "available": False, "error": err or "browser unavailable"}

    response = None
    url = str(args.get("url") or "").strip()
    if url and name != "browser_download":
        response, nav_err = await _do_navigate(page, url, args)
        if nav_err is not None:
            return nav_err

    if name in {"browser_open", "browser_navigate"}:
        if not url:
            return {"ok": False, "error": "url is required"}
        summary = await _build_navigation_summary(page, response)
        _record_action_trace("open", page=page, selector=url)
        return summary

    if name == "browser_back":
        wait_until = str(args.get("wait_until") or "domcontentloaded")
        try:
            timeout_ms = max(250, min(int(args.get("timeout_ms") or 15_000), 300_000))
        except (TypeError, ValueError):
            return {"ok": False, "error": "timeout_ms must be an integer"}
        _clear_refs()
        back_resp = await page.go_back(wait_until=wait_until, timeout=timeout_ms)
        return await _build_navigation_summary(page, back_resp)

    if name == "browser_wait_for":
        selector = str(args.get("selector") or "").strip()
        text = str(args.get("text") or "").strip()
        if not selector and not text:
            return {"ok": False, "error": "selector or text is required"}
        try:
            timeout_ms = max(50, min(int(args.get("timeout_ms") or 5000), 300_000))
        except (TypeError, ValueError):
            return {"ok": False, "error": "timeout_ms must be an integer"}
        try:
            if selector:
                if hasattr(page, "wait_for_selector"):
                    await page.wait_for_selector(selector, timeout=timeout_ms)
                else:
                    await page.locator(selector).first.wait_for(timeout=timeout_ms)
            if text:
                await page.get_by_text(text, exact=False).first.wait_for(timeout=timeout_ms)
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "error": f"wait_for timed out or failed: {type(exc).__name__}: {exc}",
                "selector": selector or None,
                "text": text or None,
            }
        return {"ok": True, "url": str(getattr(page, "url", "") or ""), "selector": selector or None, "text": text or None}

    if name == "browser_snapshot":
        interactive_only = bool(args.get("interactive_only", True))
        try:
            max_items = max(1, min(int(args.get("max_items") or DEFAULT_SNAPSHOT_MAX_ITEMS), 500))
        except (TypeError, ValueError):
            return {"ok": False, "error": "max_items must be an integer"}
        elements = await _collect_page_elements(page, interactive_only=interactive_only)
        elements = _prioritize_snapshot_elements(elements)
        _STATE["refs_stale"] = False
        _STATE["generation_id"] = int(_STATE.get("generation_id") or 0) + 1
        gen_id = _STATE["generation_id"]
        registered = _register_elements(elements, page)
        for ent in registered:
            ent["generation_id"] = gen_id

        webmcp_tools = await discover_webmcp_tools(page)
        _STATE["webmcp_tools"] = webmcp_tools

        lines: list[str] = []
        if webmcp_tools:
            lines.append(f"[WEBMCP_TOOLS count={len(webmcp_tools)}]")
            for wt in webmcp_tools[:5]:
                lines.append(f"webmcp {wt.get('name')} ({wt.get('kind')}): schema={json.dumps(wt.get('inputSchema') or {}, separators=(',', ':'))[:240]}")
        lines.extend(_format_ref_line(entry) for entry in registered[:max_items])

        page_url = str(getattr(page, "url", "") or "")
        title = ""
        try:
            title = str(await page.title() or "")
        except Exception:  # noqa: BLE001
            title = ""
        body_text = ""
        try:
            body_text = str(await page.inner_text("body") or "")
        except Exception:  # noqa: BLE001
            body_text = ""
        wrapped, shown_count, truncated = _format_wrapped_refs(
            lines,
            source=page_url or "browser",
            max_chars=SNAPSHOT_MAX_CHARS,
        )
        if len(registered) > max_items:
            truncated = True

        # Track origin in SOPGuard ledger
        try:
            from jarvis_one.platform.hooks import get_origin_taint_ledger

            ledger = get_origin_taint_ledger()
            ledger.set_active_origin(str(args.get("session_id") or "default"), page_url)
            if body_text:
                ledger.record_extraction(str(args.get("session_id") or "default"), page_url, body_text[:2000])
        except Exception:  # noqa: BLE001
            pass

        interactive_count = sum(1 for e in registered if e.get("role") not in {"heading", "img", "navigation", "main", "article", "table"})
        result: dict[str, Any] = {
            "ok": True,
            "url": page_url,
            "title": title,
            "snapshot": wrapped,
            "generation_id": gen_id,
            "ref_count": shown_count,
            "total_elements": len(registered),
            "interactive_dom_count": interactive_count,
            "truncated": truncated,
            "interactive_only": interactive_only,
            "estimated_tokens": (len(wrapped) + 3) // 4,
            "cdp_sources": (_STATE.get("cdp_meta") or {}).get("sources", ["js_dom"]),
            "webmcp_tools": webmcp_tools,
            "visual_fallback_recommended": interactive_count < 3,
        }
        gate = detect_human_gate(page_url, title, body_text) or detect_handoff_gate(page_url, title, body_text)
        if gate is not None:
            sess = get_browser_daemon().handoff.request_handoff(
                url=page_url,
                reason=gate["reason"],
                kind=gate["kind"],
            )
            result["status"] = gate["status"]
            result["human_handoff_message"] = gate["human_handoff_message"]
            result["human_gate"] = gate["kind"]
            result["handoff_session_id"] = sess.session_id
        return result

    if name == "browser_find":
        query = str(args.get("query") or "").strip()
        if not query:
            return {"ok": False, "error": "query is required"}
        try:
            max_results = max(1, min(int(args.get("max_results") or 20), 100))
        except (TypeError, ValueError):
            return {"ok": False, "error": "max_results must be an integer"}
        refresh = bool(args.get("refresh", False))
        elements = list(_STATE.get("snapshot_elements") or [])
        if refresh or not elements:
            raw = await _collect_page_elements(page, interactive_only=False)
            elements = _register_elements(raw, page)
        q_low = query.lower()
        q_tokens = [tok for tok in re.split(r"\s+", q_low) if tok]
        matched: list[dict[str, Any]] = []
        for entry in elements:
            haystack = " ".join(
                str(entry.get(k) or "")
                for k in ("role", "name", "tag", "type", "value", "href", "selector")
            ).lower()
            if q_low in haystack or (q_tokens and all(tok in haystack for tok in q_tokens)):
                matched.append(entry)
                if len(matched) >= max_results:
                    break
        page_url = str(getattr(page, "url", "") or "")
        lines = [_format_ref_line(entry) for entry in matched]
        wrapped, shown_count, truncated = _format_wrapped_refs(
            lines,
            source=page_url or "browser",
            max_chars=SNAPSHOT_MAX_CHARS,
        )
        return {
            "ok": True,
            "url": page_url,
            "query": query,
            "matches": wrapped,
            "match_count": shown_count,
            "total_matches": len(matched),
            "refs": [m["ref"] for m in matched[:shown_count]],
            "truncated": truncated,
            "estimated_tokens": (len(wrapped) + 3) // 4,
        }

    if name == "browser_extract":
        selector = str(args.get("selector") or "body").strip() or "body"
        scroll_to = str(args.get("scroll_to") or "").strip()
        if scroll_to:
            try:
                target = page.get_by_text(scroll_to, exact=False).first
                await target.scroll_into_view_if_needed(timeout=10_000)
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "error": f"could not scroll to target: {type(exc).__name__}: {exc}"}
        try:
            max_chars = max(200, min(int(args.get("max_chars") or 4000), 12000))
            max_links = max(1, min(int(args.get("max_links") or 2000), 20000))
        except (TypeError, ValueError):
            return {"ok": False, "error": "max_chars and max_links must be integers"}
        title = await page.title()
        loc = page.locator(selector)
        count = await loc.count()
        if count > 1:
            blocks = []
            for i in range(count):
                try:
                    blocks.append(await loc.nth(i).inner_text(timeout=10_000))
                except Exception:  # noqa: BLE001
                    continue
            text = "\n\n".join(blocks)
        elif count == 1:
            text = await loc.first.inner_text(timeout=10_000)
        else:
            text = ""
        root_selector = json.dumps(selector)
        links = await page.eval_on_selector_all(
            "a[href]",
            f"""els => {{
                const root = document.querySelector({root_selector});
                const scoped = root
                    ? els.filter(a => root === a || root.contains(a))
                    : els;
                return scoped.slice(0, {max_links}).map(a => ({{
                    text: (a.innerText || '').trim().slice(0, 80),
                    href: a.href,
                    fragment: (() => {{ try {{ return new URL(a.href).hash || ''; }} catch (_) {{ return ''; }} }})()
                }}));
            }}""",
        )
        result = {
            "ok": True,
            "url": page.url,
            "title": title,
            "text": str(text or "").strip()[:max_chars],
            "links": links,
        }
        if scroll_to:
            result["scroll_target"] = scroll_to
            result["scrollY"] = await page.evaluate("() => window.scrollY")
        mode = str(args.get("format") or "").strip().lower()
        if mode == "table" or bool(args.get("tables")):
            tables = await page.eval_on_selector_all(
                str(args.get("table_selector") or "table"),
                """tables => tables.map(table => {
                    const rows = Array.from(table.querySelectorAll('tr'));
                    const normalized = rows.map(row =>
                        Array.from(row.querySelectorAll('th,td')).map(cell =>
                            (cell.innerText || '').trim().replace(/\\s+/g, ' ')
                        )
                    ).filter(row => row.length);
                    return {
                        headers: normalized[0] || [],
                        rows: normalized.slice(1)
                    };
                })""",
            )
            result["tables"] = tables
            result["table_count"] = len(tables)
        if mode == "code_blocks" or bool(args.get("code_blocks")):
            code_blocks = await page.eval_on_selector_all(
                str(args.get("code_selector") or "pre"),
                """blocks => blocks.map(block => {
                    const code = block.querySelector('code');
                    const cls = code ? (code.className || '') : '';
                    const match = cls.match(/(?:language|lang)-([\\w+-]+)/);
                    return {
                        language: match ? match[1] : '',
                        code: (code ? code.textContent : block.textContent) || ''
                    };
                })""",
            )
            result["code_blocks"] = code_blocks
            result["code_block_count"] = len(code_blocks)
        return result

    if name == "browser_click":
        if args.get("ref") and (
            _STATE.get("refs_stale")
            or (args.get("generation_id") is not None and int(args["generation_id"]) != int(_STATE.get("generation_id") or 0))
        ):
            return {"ok": False, "stale_ref": True, "error": "stale_ref: re-run browser_snapshot"}
        loc, entry, loc_err = _resolve_target_locator(page, ref=args.get("ref"), selector=args.get("selector"))
        if loc_err:
            return {"ok": False, "error": loc_err}
        if entry and not args.get("approved"):
            from jarvis_one.platform.hooks import _DESTRUCTIVE_BROWSER_RE

            label_haystack = f"{entry.get('name', '')} {entry.get('aria_label', '')} {entry.get('text_snippet', '')}"
            m = _DESTRUCTIVE_BROWSER_RE.search(label_haystack)
            if m:
                return {
                    "ok": False,
                    "blocked": True,
                    "code": "destructive_browser_action",
                    "error": f"destructive_browser_gate: control {m.group(0)!r} requires approved=True",
                }
        ok_pre, pre_err = await precheck_action_target(page, loc, action="click")
        if not ok_pre and pre_err is not None:
            return pre_err
        captured_dl: dict[str, Any] = {}
        dl_task: Optional[asyncio.Task[Any]] = None

        def _on_click_dl(dl: Any) -> None:
            async def _save() -> None:
                try:
                    suggested = str(getattr(dl, "suggested_filename", "") or "download.bin")
                    tpath, perr = _resolve_download_path("", suggested)
                    if tpath is not None and not perr:
                        await dl.save_as(str(tpath))
                        if tpath.is_file():
                            captured_dl["saved_path"] = str(tpath)
                            captured_dl["bytes"] = tpath.stat().st_size
                            captured_dl["suggested_filename"] = suggested
                except Exception:  # noqa: BLE001
                    pass

            nonlocal dl_task
            try:
                dl_task = asyncio.create_task(_save())
            except RuntimeError:
                pass

        if hasattr(page, "on"):
            try:
                page.on("download", _on_click_dl)
            except Exception:  # noqa: BLE001
                pass
        try:
            await loc.click(timeout=10_000)
            grace_s = 2.5 if (entry and str(entry.get("role") or "").lower() == "link") else 0.3
            waited = 0.0
            while dl_task is None and waited < grace_s:
                await asyncio.sleep(0.25)
                waited += 0.25
            if dl_task is not None:
                try:
                    await asyncio.wait_for(dl_task, timeout=240.0)
                except Exception:  # noqa: BLE001
                    pass
        finally:
            if hasattr(page, "remove_listener"):
                try:
                    page.remove_listener("download", _on_click_dl)
                except Exception:  # noqa: BLE001
                    pass
        clicked = entry["ref"] if entry else str(args.get("selector") or "").strip()
        _record_action_trace("click", page=page, entry=entry, selector=str(args.get("selector") or ""))
        out_click: dict[str, Any] = {"ok": True, "url": page.url, "title": await page.title(), "clicked": clicked}
        if captured_dl:
            out_click.update(captured_dl)
        return out_click

    if name == "browser_type":
        if args.get("ref") and (
            _STATE.get("refs_stale")
            or (args.get("generation_id") is not None and int(args["generation_id"]) != int(_STATE.get("generation_id") or 0))
        ):
            return {"ok": False, "stale_ref": True, "error": "stale_ref: re-run browser_snapshot"}
        loc, entry, loc_err = _resolve_target_locator(page, ref=args.get("ref"), selector=args.get("selector"))
        if loc_err:
            return {"ok": False, "error": loc_err}
        ok_pre, pre_err = await precheck_action_target(page, loc, action="type")
        if not ok_pre and pre_err is not None:
            return pre_err
        text = str(args.get("text") or "")
        if entry and entry.get("contenteditable") and hasattr(loc, "click"):
            await loc.click(timeout=10_000)
            if hasattr(page, "keyboard") and hasattr(page.keyboard, "type"):
                await page.keyboard.type(text)
            else:
                await loc.fill(text, timeout=10_000)
        else:
            await loc.fill(text, timeout=10_000)
        submit = bool(args.get("submit", False))
        if submit:
            await loc.press("Enter")
        _record_action_trace(
            "type",
            page=page,
            entry=entry,
            selector=str(args.get("selector") or ""),
            value=text,
            submit=submit,
        )
        res = {"ok": True, "url": page.url, "typed_chars": len(text)}
        if entry:
            res["ref"] = entry["ref"]
        return res

    if name == "browser_fill_form":
        fields = args.get("fields")
        if not isinstance(fields, list) or not fields:
            return {"ok": False, "error": "fields must be a non-empty list"}
        results: list[dict[str, Any]] = []
        errors: list[str] = []
        for idx, spec in enumerate(fields):
            if not isinstance(spec, dict):
                errors.append(f"field[{idx}] must be an object")
                results.append({"index": idx, "ok": False, "error": "must be an object"})
                continue
            loc, entry, loc_err = _resolve_target_locator(
                page,
                ref=spec.get("ref"),
                selector=spec.get("selector"),
            )
            if loc_err:
                errors.append(f"field[{idx}]: {loc_err}")
                results.append({"index": idx, "ok": False, "error": loc_err})
                continue
            target_label = entry["ref"] if entry else str(spec.get("selector") or "")
            raw_val = spec.get("value")
            kind = str(spec.get("kind") or spec.get("type") or "").strip().lower()
            if not kind and entry:
                role = str(entry.get("role") or "").lower()
                input_type = str(entry.get("type") or "").lower()
                tag = str(entry.get("tag") or "").lower()
                if input_type == "checkbox" or role in {"checkbox", "switch"}:
                    kind = "checkbox"
                elif input_type == "radio" or role == "radio":
                    kind = "radio"
                elif tag == "select" or role in {"combobox", "listbox"}:
                    kind = "select"
                else:
                    kind = "text"
            if not kind:
                kind = "text"
            try:
                if kind in {"checkbox", "switch"}:
                    checked = raw_val if isinstance(raw_val, bool) else str(raw_val or "").strip().lower() in _TRUTHY_VALUES
                    if hasattr(loc, "set_checked"):
                        await loc.set_checked(checked, timeout=10_000)
                    elif checked:
                        await loc.check(timeout=10_000)
                    else:
                        await loc.uncheck(timeout=10_000)
                elif kind == "radio":
                    checked = True if raw_val is None else (raw_val if isinstance(raw_val, bool) else str(raw_val).strip().lower() in _TRUTHY_VALUES)
                    if checked:
                        await loc.check(timeout=10_000)
                    elif hasattr(loc, "set_checked"):
                        await loc.set_checked(False, timeout=10_000)
                elif kind in {"select", "combobox"}:
                    await loc.select_option(str(raw_val if raw_val is not None else ""), timeout=10_000)
                else:
                    await loc.fill(str(raw_val if raw_val is not None else ""), timeout=10_000)
                results.append({"index": idx, "target": target_label, "kind": kind, "ok": True})
            except Exception as exc:  # noqa: BLE001
                msg = f"{type(exc).__name__}: {exc}"
                errors.append(f"field[{idx}] ({target_label}): {msg}")
                results.append({"index": idx, "target": target_label, "kind": kind, "ok": False, "error": msg})
        filled = sum(1 for r in results if r.get("ok"))
        return {
            "ok": len(errors) == 0,
            "filled": filled,
            "total": len(fields),
            "results": results,
            "errors": errors,
        }

    if name in {"browser_select_option", "browser_select"}:
        if args.get("ref") and (
            _STATE.get("refs_stale")
            or (args.get("generation_id") is not None and int(args["generation_id"]) != int(_STATE.get("generation_id") or 0))
        ):
            return {"ok": False, "stale_ref": True, "error": "stale_ref: re-run browser_snapshot"}
        loc, entry, loc_err = _resolve_target_locator(page, ref=args.get("ref"), selector=args.get("selector"))
        if loc_err:
            return {"ok": False, "error": loc_err}
        ok_pre, pre_err = await precheck_action_target(page, loc, action="select")
        if not ok_pre and pre_err is not None:
            return pre_err
        val_arg = args.get("value")
        lbl_arg = args.get("label")
        idx_arg = args.get("index")
        try:
            if val_arg is not None:
                selected = await loc.select_option(str(val_arg), timeout=10_000)
            elif lbl_arg is not None:
                selected = await loc.select_option(label=str(lbl_arg), timeout=10_000)
            elif idx_arg is not None:
                selected = await loc.select_option(index=int(idx_arg), timeout=10_000)
            else:
                return {"ok": False, "error": "value, label, or index is required"}
        except Exception:
            # Fallback for custom ARIA cascading dropdowns
            target_text = str(lbl_arg or val_arg or "")
            if not target_text:
                raise
            await loc.click(timeout=5_000)
            opt = page.get_by_role("option", name=target_text).first
            await opt.click(timeout=5_000)
            selected = [target_text]
        _record_action_trace(
            "select",
            page=page,
            entry=entry,
            selector=str(args.get("selector") or ""),
            value=str(val_arg if val_arg is not None else (lbl_arg or idx_arg or "")),
        )
        return {
            "ok": True,
            "selected": selected,
            "target": entry["ref"] if entry else str(args.get("selector") or ""),
        }

    if name == "browser_press_key":
        key = str(args.get("key") or "").strip()
        if not key:
            return {"ok": False, "error": "key is required"}
        if args.get("ref") or args.get("selector"):
            loc, entry, loc_err = _resolve_target_locator(page, ref=args.get("ref"), selector=args.get("selector"))
            if loc_err:
                return {"ok": False, "error": loc_err}
            await loc.press(key, timeout=10_000)
            return {"ok": True, "key": key, "target": entry["ref"] if entry else str(args.get("selector") or "")}
        await page.keyboard.press(key)
        return {"ok": True, "key": key}

    if name in {"browser_file_upload", "browser_upload"}:
        if args.get("ref") and (
            _STATE.get("refs_stale")
            or (args.get("generation_id") is not None and int(args["generation_id"]) != int(_STATE.get("generation_id") or 0))
        ):
            return {"ok": False, "stale_ref": True, "error": "stale_ref: re-run browser_snapshot"}
        loc, entry, loc_err = _resolve_target_locator(page, ref=args.get("ref"), selector=args.get("selector"))
        if loc_err:
            return {"ok": False, "error": loc_err}
        raw_paths = args.get("file_paths")
        if raw_paths is None and args.get("file_path"):
            raw_paths = [args["file_path"]]
        if not isinstance(raw_paths, list) or not raw_paths:
            return {"ok": False, "error": "file_paths or file_path must be provided"}
        resolved_paths: list[str] = []
        missing: list[str] = []
        for raw_p in raw_paths:
            cand = Path(str(raw_p)).expanduser()
            if not cand.is_file():
                missing.append(str(raw_p))
            else:
                resolved_paths.append(str(cand.resolve()))
        if missing:
            return {"ok": False, "error": f"file(s) do not exist: {missing}", "missing_files": missing}
        await loc.set_input_files(resolved_paths, timeout=10_000)
        return {
            "ok": True,
            "uploaded": resolved_paths,
            "count": len(resolved_paths),
            "target": entry["ref"] if entry else str(args.get("selector") or ""),
        }

    if name == "browser_download":
        has_trigger = bool(args.get("ref") or args.get("selector"))
        if not has_trigger and not url:
            return {"ok": False, "error": "ref, selector, or url is required"}
        if url:
            url_err = _validate_browser_url(url)
            if url_err:
                return {"ok": False, "error": url_err}
        try:
            timeout_ms = max(250, min(int(args.get("timeout_ms") or 30_000), 300_000))
        except (TypeError, ValueError):
            return {"ok": False, "error": "timeout_ms must be an integer"}
        dest_raw = str(args.get("dest_path") or "").strip()
        try:
            async with page.expect_download(timeout=timeout_ms) as download_info:
                if has_trigger:
                    loc, _entry, loc_err = _resolve_target_locator(
                        page,
                        ref=args.get("ref"),
                        selector=args.get("selector"),
                    )
                    if loc_err:
                        return {"ok": False, "error": loc_err}
                    await loc.click(timeout=timeout_ms)
                else:
                    nav_resp = None
                    try:
                        nav_resp = await page.goto(url, timeout=timeout_ms)
                    except Exception as nav_exc:  # noqa: BLE001
                        msg = str(nav_exc).lower()
                        if "download" not in msg and "err_aborted" not in msg:
                            raise
                    if nav_resp is not None:
                        ctype = str((getattr(nav_resp, "headers", None) or {}).get("content-type") or "").lower()
                        cdisp = str((getattr(nav_resp, "headers", None) or {}).get("content-disposition") or "").lower()
                        if "text/html" in ctype and "attachment" not in cdisp:
                            # Give JS/meta-refresh redirects 1.5s to trigger a download; otherwise fail fast
                            await asyncio.sleep(1.5)
                            raise RuntimeError("html_page_not_download")
            download = await download_info.value
            suggested = str(getattr(download, "suggested_filename", "") or "download.bin")
            target_path, path_err = _resolve_download_path(dest_raw, suggested)
            if path_err or target_path is None:
                return {"ok": False, "error": path_err or "invalid download path"}
            await download.save_as(str(target_path))
            if not target_path.is_file():
                return {"ok": False, "error": f"download did not create file at {target_path}"}
            _record_action_trace("download", page=page, selector=url or str(args.get("ref") or ""), value=str(target_path))
            return {
                "ok": True,
                "saved_path": str(target_path),
                "bytes": target_path.stat().st_size,
                "suggested_filename": suggested,
            }
        except Exception as exc:  # noqa: BLE001
            if "html_page_not_download" in str(exc):
                return {
                    "ok": False,
                    "error": "URL returned an HTML page (not a file download); use browser(action='open', url=...) to inspect [ref=eN] download links first.",
                }
            return {"ok": False, "error": f"download failed: {type(exc).__name__}: {exc}"}

    if name == "browser_handle_dialog":
        accept = bool(args.get("accept", True))
        prompt_text = args.get("prompt_text")
        policy = {"accept": accept, "prompt_text": str(prompt_text) if prompt_text is not None else None}
        _STATE["dialog_policy"] = policy
        _ensure_dialog_handler(page)
        return {
            "ok": True,
            "policy": policy,
            "last_dialog": _STATE.get("last_dialog"),
        }

    if name == "browser_mouse_click_xy":
        x = args.get("x")
        y = args.get("y")
        query = str(args.get("query") or "").strip()
        if (x is None or y is None) and query:
            pt, g_err = await _vision_ground_xy(page, query)
            if pt is None:
                return {"ok": False, "available": False, "error": g_err or "vision grounding failed"}
            x, y = pt
        if x is None or y is None:
            return {"ok": False, "error": "x and y coordinates (or query) are required"}
        try:
            fx, fy = float(x), float(y)
        except (TypeError, ValueError):
            return {"ok": False, "error": "x and y must be numeric"}
        button = str(args.get("button") or "left")
        click_count = max(1, min(int(args.get("click_count") or 1), 3))
        await page.mouse.click(fx, fy, button=button, click_count=click_count)
        return {"ok": True, "x": fx, "y": fy, "button": button, "click_count": click_count}

    if name == "browser_mouse_wheel":
        try:
            dx = float(args.get("dx") or 0)
            dy = float(args.get("dy") or 0)
        except (TypeError, ValueError):
            return {"ok": False, "error": "dx and dy must be numeric"}
        await page.mouse.wheel(dx, dy)
        return {"ok": True, "dx": dx, "dy": dy}

    if name == "browser_screenshot":
        out_raw = str(args.get("path") or "").strip()
        out_dir = (DATA_DIR / "screenshots").resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        if not out_raw:
            out_path = out_dir / "browser_shot.png"
        else:
            cand = Path(out_raw)
            out_path = cand.resolve() if cand.is_absolute() else (out_dir / cand).resolve()
            try:
                out_path.relative_to(out_dir)
            except ValueError:
                return {"ok": False, "error": f"screenshot path must reside inside {out_dir}"}
        out_path.parent.mkdir(parents=True, exist_ok=True)
        await page.screenshot(path=str(out_path), full_page=bool(args.get("full_page", False)))
        return {"ok": True, "path": str(out_path), "bytes": out_path.stat().st_size}

    if name == "browser_cdp":
        method = str(args.get("method") or "").strip()
        if not method:
            return {"ok": False, "error": "method is required"}
        params = args.get("params") if isinstance(args.get("params"), dict) else {}
        ctx = getattr(page, "context", None)
        if ctx is None or not hasattr(ctx, "new_cdp_session"):
            return {"ok": False, "error": "CDP session unavailable on current browser context"}
        cdp = _STATE.get("cdp_session")
        if cdp is None or _STATE.get("cdp_session_page") is not page:
            cdp = await ctx.new_cdp_session(page)
            _STATE["cdp_session"] = cdp
            _STATE["cdp_session_page"] = page
        res = await cdp.send(method, params)
        return {"ok": True, "method": method, "result": res}

    if name in {"browser_webmcp", "browser_webmcp_call"}:
        tool_name = str(args.get("tool_name") or args.get("name") or "").strip()
        if not tool_name:
            tools = await discover_webmcp_tools(page)
            return {"ok": True, "tools": tools, "count": len(tools)}
        call_args = args.get("args") if isinstance(args.get("args"), dict) else {}
        return await execute_webmcp_tool(page, tool_name, call_args)

    if name == "browser_console_network":
        limit = max(1, min(int(args.get("limit") or 10), 50))
        raw_console = list(_STATE.get("console_errors") or [])[-limit:]
        raw_net = list(_STATE.get("network_errors") or [])[-limit:]
        console_errs = [
            {k: (str(v)[:240] if k == "text" else v) for k, v in item.items()}
            if isinstance(item, dict) else str(item)[:240]
            for item in raw_console
        ]
        net_errs = [
            {k: (str(v)[:240] if k in {"url", "status_text", "failure"} else v) for k, v in item.items()}
            if isinstance(item, dict) else str(item)[:240]
            for item in raw_net
        ]
        if bool(args.get("clear", False)):
            _STATE["console_errors"] = []
            _STATE["network_errors"] = []
        return {
            "ok": True,
            "url": str(getattr(page, "url", "") or ""),
            "console_errors": console_errs,
            "network_errors": net_errs,
            "console_count": len(console_errs),
            "network_count": len(net_errs),
        }

    if name == "browser_compile_macro":
        from jarvis_one.platform.web_macro_compiler import compile_web_macro

        mname = str(args.get("name") or "").strip()
        if not mname:
            return {"ok": False, "error": "name is required"}
        trace = list(args.get("trace") or _STATE.get("action_trace") or [])
        params = args.get("params") if isinstance(args.get("params"), dict) else None
        return compile_web_macro(
            mname,
            trace,
            params=params,
            url=str(args.get("url") or getattr(page, "url", "") or ""),
            description=str(args.get("description") or ""),
            safety_blocked=bool(args.get("safety_blocked", False)),
            has_untrusted_injection=bool(args.get("has_untrusted_injection", False)),
        )

    if name == "browser_handoff":
        daemon = get_browser_daemon()
        action = str(args.get("action") or "status").strip().lower()
        if action == "request":
            sess = daemon.handoff.request_handoff(
                url=str(args.get("url") or getattr(page, "url", "") or ""),
                reason=str(args.get("reason") or "Human verification required"),
                kind=str(args.get("kind") or "human_gate"),
                session_id=args.get("session_id"),
            )
            return {"ok": True, **sess.to_dict()}
        if action == "resume":
            sid = str(args.get("session_id") or "").strip()
            return daemon.handoff.resume_handoff(sid, note=str(args.get("note") or ""))
        if action == "wait":
            sid = str(args.get("session_id") or "").strip()
            timeout = float(args.get("timeout") or 300.0)
            return await daemon.handoff.wait_for_resume(sid, timeout=timeout)
        return daemon.status()

    if name == "browser_visual_ground":
        from jarvis_one.platform.browser_visual_fallback import escalate_visual_grounding

        dom_cnt = int(args.get("interactive_dom_count") if args.get("interactive_dom_count") is not None else len(_STATE.get("snapshot_elements") or []))
        dom_fails = int(args.get("dom_failures") or 0)
        return await escalate_visual_grounding(
            page,
            query=str(args.get("query") or ""),
            interactive_dom_count=dom_cnt,
            dom_failures=dom_fails,
        )

    return {"ok": False, "error": f"unknown browser tool {name!r}"}


_TOOLS: list[types.Tool] = [
    types.Tool(
        name="browser_open",
        description="Open a web URL in Playwright browser and return page title, text excerpt, and human-gate status.",
        input_schema={
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "wait_until": {"type": "string"},
                "width": {"type": "integer", "minimum": 320, "maximum": 3840},
                "height": {"type": "integer", "minimum": 240, "maximum": 2160},
                "timeout_ms": {"type": "integer", "minimum": 250, "maximum": 300000},
            },
            "required": ["url"],
        },
    ),
    types.Tool(
        name="browser_navigate",
        description="Navigate the active tab to a web URL, clearing cached refs and checking for CAPTCHA/2FA gates.",
        input_schema={
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "wait_until": {"type": "string"},
                "timeout_ms": {"type": "integer", "minimum": 250, "maximum": 300000},
            },
            "required": ["url"],
        },
    ),
    types.Tool(
        name="browser_back",
        description="Navigate back in browser history and clear cached refs.",
        input_schema={
            "type": "object",
            "properties": {
                "wait_until": {"type": "string"},
                "timeout_ms": {"type": "integer", "minimum": 250, "maximum": 300000},
            },
        },
    ),
    types.Tool(
        name="browser_wait_for",
        description="Wait for a CSS selector and/or visible text to appear on the page.",
        input_schema={
            "type": "object",
            "properties": {
                "selector": {"type": "string"},
                "text": {"type": "string"},
                "timeout_ms": {"type": "integer", "minimum": 50, "maximum": 300000},
            },
        },
    ),
    types.Tool(
        name="browser_snapshot",
        description="Capture a compact pruned accessibility snapshot ([ref=eN] lines), hard-capped to <=800 tokens and wrapped in <untrusted_reference_data>.",
        input_schema={
            "type": "object",
            "properties": {
                "interactive_only": {"type": "boolean"},
                "max_items": {"type": "integer", "minimum": 1, "maximum": 500},
            },
        },
    ),
    types.Tool(
        name="browser_find",
        description="Search the full ARIA/DOM element list for items below the fold or beyond the top 80, returning matching [ref=eN] entries.",
        input_schema={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "max_results": {"type": "integer", "minimum": 1, "maximum": 100},
                "refresh": {"type": "boolean"},
            },
            "required": ["query"],
        },
    ),
    types.Tool(
        name="browser_extract",
        description="Extract visible text and top links from a CSS selector (optionally navigating to url first).",
        input_schema={
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "selector": {"type": "string"},
                "max_chars": {"type": "integer"},
                "max_links": {"type": "integer", "minimum": 1, "maximum": 20000},
                "format": {"type": "string", "enum": ["text", "table", "code_blocks"]},
                "table_selector": {"type": "string"},
                "code_selector": {"type": "string"},
                "scroll_to": {"type": "string"},
                "width": {"type": "integer", "minimum": 320, "maximum": 3840},
                "height": {"type": "integer", "minimum": 240, "maximum": 2160},
                "timeout_ms": {"type": "integer", "minimum": 250, "maximum": 300000},
            },
        },
    ),
    types.Tool(
        name="browser_click",
        description="Click an element matched by [ref=eN] or CSS selector (optionally navigating to url first).",
        input_schema={
            "type": "object",
            "properties": {
                "ref": {"type": "string"},
                "selector": {"type": "string"},
                "url": {"type": "string"},
                "width": {"type": "integer", "minimum": 320, "maximum": 3840},
                "height": {"type": "integer", "minimum": 240, "maximum": 2160},
                "timeout_ms": {"type": "integer", "minimum": 250, "maximum": 300000},
            },
        },
    ),
    types.Tool(
        name="browser_type",
        description="Fill text into a [ref=eN] or CSS selector and optionally press Enter (submit=true).",
        input_schema={
            "type": "object",
            "properties": {
                "ref": {"type": "string"},
                "selector": {"type": "string"},
                "text": {"type": "string"},
                "submit": {"type": "boolean"},
                "url": {"type": "string"},
                "width": {"type": "integer", "minimum": 320, "maximum": 3840},
                "height": {"type": "integer", "minimum": 240, "maximum": 2160},
                "timeout_ms": {"type": "integer", "minimum": 250, "maximum": 300000},
            },
            "required": ["text"],
        },
    ),
    types.Tool(
        name="browser_fill_form",
        description="Batch-fill multiple form fields (textbox, checkbox, radio, select) in a single call.",
        input_schema={
            "type": "object",
            "properties": {
                "fields": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "ref": {"type": "string"},
                            "selector": {"type": "string"},
                            "value": {},
                            "kind": {"type": "string", "enum": ["text", "checkbox", "radio", "select"]},
                        },
                        "required": ["value"],
                    },
                },
            },
            "required": ["fields"],
        },
    ),
    types.Tool(
        name="browser_select_option",
        description="Select an option in a <select> element by value, label, or index.",
        input_schema={
            "type": "object",
            "properties": {
                "ref": {"type": "string"},
                "selector": {"type": "string"},
                "value": {"type": "string"},
                "label": {"type": "string"},
                "index": {"type": "integer", "minimum": 0},
            },
        },
    ),
    types.Tool(
        name="browser_press_key",
        description="Press a keyboard key on the active page or on a specific [ref=eN] / selector.",
        input_schema={
            "type": "object",
            "properties": {
                "key": {"type": "string"},
                "ref": {"type": "string"},
                "selector": {"type": "string"},
            },
            "required": ["key"],
        },
    ),
    types.Tool(
        name="browser_tabs",
        description="Manage browser tabs: list, new, select, or close.",
        input_schema={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "new", "select", "close"]},
                "index": {"type": "integer", "minimum": 0},
                "url": {"type": "string"},
                "wait_until": {"type": "string"},
                "timeout_ms": {"type": "integer", "minimum": 250, "maximum": 300000},
            },
            "required": ["action"],
        },
    ),
    types.Tool(
        name="browser_file_upload",
        description="Upload one or more verified local files into a file input element.",
        input_schema={
            "type": "object",
            "properties": {
                "ref": {"type": "string"},
                "selector": {"type": "string"},
                "file_paths": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["file_paths"],
        },
    ),
    types.Tool(
        name="browser_download",
        description="Trigger a download via ref/selector click or URL and save it to a verified local path.",
        input_schema={
            "type": "object",
            "properties": {
                "ref": {"type": "string"},
                "selector": {"type": "string"},
                "url": {"type": "string"},
                "dest_path": {"type": "string"},
                "timeout_ms": {"type": "integer", "minimum": 250, "maximum": 300000},
            },
        },
    ),
    types.Tool(
        name="browser_handle_dialog",
        description="Configure active JS dialog handler (alert/confirm/prompt) and return last dialog info.",
        input_schema={
            "type": "object",
            "properties": {
                "accept": {"type": "boolean"},
                "prompt_text": {"type": "string"},
            },
        },
    ),
    types.Tool(
        name="browser_mouse_click_xy",
        description="Click viewport coordinates (x, y), or optionally locate a visual element via query.",
        input_schema={
            "type": "object",
            "properties": {
                "x": {"type": "number"},
                "y": {"type": "number"},
                "button": {"type": "string", "enum": ["left", "right", "middle"]},
                "click_count": {"type": "integer", "minimum": 1, "maximum": 3},
                "query": {"type": "string"},
            },
        },
    ),
    types.Tool(
        name="browser_mouse_wheel",
        description="Scroll the page using mouse wheel deltas (dx, dy).",
        input_schema={
            "type": "object",
            "properties": {
                "dx": {"type": "number"},
                "dy": {"type": "number"},
            },
        },
    ),
    types.Tool(
        name="browser_screenshot",
        description="Capture a screenshot of the current or target url page.",
        input_schema={
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "path": {"type": "string"},
                "full_page": {"type": "boolean"},
                "width": {"type": "integer", "minimum": 320, "maximum": 3840},
                "height": {"type": "integer", "minimum": 240, "maximum": 2160},
            },
        },
    ),
    types.Tool(
        name="browser_close",
        description="Close the Playwright browser session (or disconnect only in cdp_attach mode).",
        input_schema={"type": "object", "properties": {}},
    ),
    types.Tool(
        name="browser_new_tab",
        description="Create a new Playwright tab, optionally navigate to a URL.",
        input_schema={
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "wait_until": {"type": "string"},
                "width": {"type": "integer", "minimum": 320, "maximum": 3840},
                "height": {"type": "integer", "minimum": 240, "maximum": 2160},
                "timeout_ms": {"type": "integer", "minimum": 250, "maximum": 300000},
            },
        },
    ),
    types.Tool(
        name="browser_select_tab",
        description="Activate an existing Playwright tab by zero-based index.",
        input_schema={
            "type": "object",
            "properties": {"index": {"type": "integer", "minimum": 0}},
            "required": ["index"],
        },
    ),
    types.Tool(
        name="browser_select",
        description="Select an option in a <select> or ARIA combobox by value, label, or index.",
        input_schema={
            "type": "object",
            "properties": {
                "ref": {"type": "string"},
                "selector": {"type": "string"},
                "value": {"type": "string"},
                "label": {"type": "string"},
                "index": {"type": "integer", "minimum": 0},
            },
        },
    ),
    types.Tool(
        name="browser_upload",
        description="Upload a local file (file_path or file_paths) into a file input element.",
        input_schema={
            "type": "object",
            "properties": {
                "ref": {"type": "string"},
                "selector": {"type": "string"},
                "file_path": {"type": "string"},
                "file_paths": {"type": "array", "items": {"type": "string"}},
            },
        },
    ),
    types.Tool(
        name="browser_cdp",
        description="Direct raw CDP escape hatch (browser_cdp(method, params={})) gated by HookEngine.",
        input_schema={
            "type": "object",
            "properties": {
                "method": {"type": "string"},
                "params": {"type": "object"},
            },
            "required": ["method"],
        },
    ),
    types.Tool(
        name="browser_webmcp_call",
        description="Discover or execute a WebMCP imperative/declarative page tool in 1 step.",
        input_schema={
            "type": "object",
            "properties": {
                "tool_name": {"type": "string"},
                "args": {"type": "object"},
            },
        },
    ),
    types.Tool(
        name="browser_console_network",
        description="Return recent JS console errors and failed XHR/fetch network requests.",
        input_schema={
            "type": "object",
            "properties": {
                "clear": {"type": "boolean"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            },
        },
    ),
    types.Tool(
        name="browser_compile_macro",
        description="Compile the verified browser action trace into a 0-LLM SHA-256-signed web macro.",
        input_schema={
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "params": {"type": "object"},
                "url": {"type": "string"},
                "description": {"type": "string"},
            },
            "required": ["name"],
        },
    ),
    types.Tool(
        name="browser_handoff",
        description="Check, request, or await JIT human handoff (login/2FA/CAPTCHA/checkout).",
        input_schema={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["status", "request", "resume", "wait"]},
                "session_id": {"type": "string"},
                "url": {"type": "string"},
                "reason": {"type": "string"},
            },
        },
    ),
    types.Tool(
        name="browser_visual_ground",
        description="Config-driven Tier 2 ONNX / Tier 3 VLM visual fallback when DOM+A11y is sparse (<3 nodes) or fails.",
        input_schema={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "interactive_dom_count": {"type": "integer"},
                "dom_failures": {"type": "integer"},
            },
        },
    ),
]


def build_server() -> Server:
    async def on_list_tools(ctx: Any, params: Any) -> Any:
        return types.ListToolsResult(tools=list(_TOOLS))

    async def on_call_tool(ctx: Any, params: Any) -> Any:
        name = str(getattr(params, "name", "") or "")
        arguments = dict(getattr(params, "arguments", None) or {})
        try:
            result = await handle_browser_tool(name, arguments)
        except Exception as exc:  # noqa: BLE001
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=json.dumps(result, ensure_ascii=False, default=str))]
        )

    return Server(
        "jarvis-playwright-mcp",
        on_list_tools=on_list_tools,
        on_call_tool=on_call_tool,
    )


async def _run() -> None:
    server = build_server()
    reaper = ensure_idle_reaper()
    try:
        async with stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())
    finally:
        if reaper is not None and not reaper.done():
            reaper.cancel()
            try:
                await reaper
            except asyncio.CancelledError:
                pass
        _STATE["reaper_task"] = None
        await _close_browser()


def main(argv: Optional[list[str]] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="JARVIS Playwright MCP stdio server")
    parser.add_argument("--user-data-dir", dest="user_data_dir", default="", help="Persistent Chromium profile directory")
    parser.add_argument("--cdp-endpoint", dest="cdp_endpoint", default="", help="CDP endpoint URL for cdp_attach mode")
    parser.add_argument("--mode", dest="mode", default="", choices=["", *BROWSER_SESSION_MODES], help="Browser session mode")
    args, _unknown = parser.parse_known_args(argv)
    if args.user_data_dir:
        _STATE["user_data_dir"] = str(args.user_data_dir).strip()
    if args.cdp_endpoint:
        _STATE["cdp_endpoint"] = validate_cdp_endpoint(str(args.cdp_endpoint).strip())
    if args.mode:
        _STATE["mode"] = str(args.mode).strip().lower()
    asyncio.run(_run())
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Local stdio MCP server for real browser automation via Playwright.

Exposes clean browser automation tools (`browser_open`, `browser_extract`,
`browser_click`, `browser_type`, `browser_screenshot`, `browser_close`) over the
Model Context Protocol (`stdio` transport) using locally installed Chromium /
Chrome / Edge — no Node `npx` dependency required.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any, Optional

import mcp.types as types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from urllib.parse import urlparse

from jarvis_one.platform.paths import DATA_DIR, REPO_ROOT

DEFAULT_IDLE_TIMEOUT_SECONDS = 120.0
CLOSE_TIMEOUT_SECONDS = 5.0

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
}
PLAYWRIGHT_PIN = "playwright>=1.40,<2"


def _get_user_data_dir() -> Optional[str]:
    env_dir = os.environ.get("JARVIS_PLAYWRIGHT_USER_DATA_DIR", "").strip()
    if env_dir:
        return env_dir
    return str(_STATE.get("user_data_dir") or "").strip() or None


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
    return any(
        _STATE.get(key) is not None
        for key in ("browser", "context", "page", "pw")
    )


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
    if (
        isinstance(existing, asyncio.Task)
        and not existing.done()
        and existing.get_loop() is loop
    ):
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


async def _ensure_page(width: int = 1280, height: int = 800, *, resize_existing: bool = True) -> tuple[Any, Optional[str]]:
    existing = _STATE.get("page")
    if existing is not None:
        try:
            is_closed = existing.is_closed() if hasattr(existing, "is_closed") else False
            if not is_closed:
                if resize_existing:
                    await existing.set_viewport_size({"width": width, "height": height})
                return existing, None
        except Exception:  # noqa: BLE001
            pass
        await _close_browser()
    try:
        from playwright.async_api import async_playwright
    except Exception as exc:  # noqa: BLE001
        return None, f"playwright package unavailable: {exc}"

    before_pids = _snapshot_child_pids()
    user_data_dir = _get_user_data_dir()
    try:
        pw = await async_playwright().start()
        browser = None
        context = None
        last_err: Optional[Exception] = None
        if user_data_dir:
            Path(user_data_dir).mkdir(parents=True, exist_ok=True)
            for channel in ("chrome", "msedge", None):
                try:
                    kwargs_p: dict[str, Any] = {
                        "headless": True,
                        "viewport": {"width": width, "height": height},
                    }
                    if channel is not None:
                        kwargs_p["channel"] = channel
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
        else:
            for channel in ("chrome", "msedge", None):
                try:
                    kwargs: dict[str, Any] = {"headless": True}
                    if channel is not None:
                        kwargs["channel"] = channel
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
                context = None
                if hasattr(browser, "new_context"):
                    context = await browser.new_context(viewport={"width": width, "height": height})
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
        after_pids = _snapshot_child_pids()
        tracked = set(_STATE.get("child_pids") or ())
        tracked.update(after_pids - before_pids)
        tracked.update(_extract_object_pids(pw, browser, context, page))
        _STATE["pw"] = pw
        _STATE["browser"] = browser
        _STATE["context"] = context
        _STATE["page"] = page
        _STATE["tabs"] = [page]
        _STATE["active_tab"] = 0
        _STATE["child_pids"] = tracked
        _touch_activity()
        ensure_idle_reaper()
        return page, None
    except Exception as exc:  # noqa: BLE001
        return None, f"browser startup failed: {exc}"


async def _close_browser(close_timeout: float = CLOSE_TIMEOUT_SECONDS) -> dict[str, Any]:
    page = _STATE.pop("page", None)
    browser = _STATE.pop("browser", None)
    context = _STATE.pop("context", None)
    pw = _STATE.pop("pw", None)
    tracked_pids = set(_STATE.get("child_pids") or ())
    tracked_pids.update(_extract_object_pids(pw, browser, context, page))
    reaper_task = _STATE.get("reaper_task")
    _STATE.update({
        "pw": None,
        "browser": None,
        "context": None,
        "page": None,
        "tabs": [],
        "active_tab": 0,
        "reaper_task": reaper_task,
        "child_pids": set(),
    })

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
    return {
        "ok": True,
        "closed": True,
        "timed_out": timed_out,
        "swept_pids": swept_pids,
    }


async def handle_browser_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    _touch_activity()
    if name == "browser_close":
        return await _close_browser()
    ensure_idle_reaper()
    if name == "browser_new_tab":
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
        url = str(args.get("url") or "").strip()
        if url:
            url_err = _validate_browser_url(url)
            if url_err:
                return {"ok": False, "error": url_err}
            response = await tab.goto(url, wait_until=str(args.get("wait_until") or "domcontentloaded"), timeout=max(250, min(int(args.get("timeout_ms") or 25000), 300000)))
        return {"ok": True, "tab": len(tabs) - 1, "tabs": len(tabs), "url": tab.url if hasattr(tab, "url") else url}
    if name == "browser_select_tab":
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
        return {"ok": True, "tab": index, "tabs": len(tabs), "url": tab.url, "title": await tab.title()}

    has_explicit_vp = ("width" in args and args.get("width") is not None) or ("height" in args and args.get("height") is not None)
    try:
        width = max(320, min(int(args.get("width") or 1280), 3840))
        height = max(240, min(int(args.get("height") or 800), 2160))
    except (TypeError, ValueError):
        return {"ok": False, "error": "width and height must be integers"}
    page, err = await _ensure_page(width=width, height=height, resize_existing=has_explicit_vp)
    if page is None:
        return {"ok": False, "available": False, "error": err or "browser unavailable"}

    url = str(args.get("url") or "").strip()
    if url:
        url_err = _validate_browser_url(url)
        if url_err:
            return {"ok": False, "error": url_err}
        wait_until = str(args.get("wait_until") or "domcontentloaded")
        try:
            timeout_ms = max(250, min(int(args.get("timeout_ms") or 25_000), 300_000))
        except (TypeError, ValueError):
            return {"ok": False, "error": "timeout_ms must be an integer"}
        try:
            response = await page.goto(url, wait_until=wait_until, timeout=timeout_ms)
        except Exception as exc:  # noqa: BLE001
            await _close_browser()
            return {"ok": False, "error": f"page navigation failed: {type(exc).__name__}: {exc}", "timeout": "TimeoutError" in type(exc).__name__}

    if name == "browser_open":
        if not url:
            return {"ok": False, "error": "url is required"}
        title = await page.title()
        text = await page.inner_text("body")
        raw_status = getattr(response, "status", None) if "response" in locals() and response is not None else None
        status_code = raw_status() if callable(raw_status) else raw_status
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
        result = {
            "ok": True,
            "url": page.url,
            "title": title,
            "excerpt": str(text or "").strip()[:2500],
            "status_code": status_code,
        }
        if status_code in {403, 404, 429}:
            result["ok"] = False
            result["error"] = f"HTTP {status_code} returned by target page"
        if challenge and (challenge.get("password_field") or challenge.get("captcha_text")):
            result["requires_user_action"] = True
            result["challenge"] = "CAPTCHA or login wall detected; pause and ask the user to complete it"
        return result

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
        selector = str(args.get("selector") or "").strip()
        if not selector:
            return {"ok": False, "error": "selector is required"}
        await page.locator(selector).first.click(timeout=10_000)
        return {"ok": True, "url": page.url, "title": await page.title(), "clicked": selector}

    if name == "browser_type":
        selector = str(args.get("selector") or "").strip()
        text = str(args.get("text") or "")
        if not selector:
            return {"ok": False, "error": "selector is required"}
        loc = page.locator(selector).first
        await loc.fill(text, timeout=10_000)
        if bool(args.get("submit", False)):
            await loc.press("Enter")
        return {"ok": True, "url": page.url, "typed_chars": len(text)}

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

    return {"ok": False, "error": f"unknown browser tool {name!r}"}


_TOOLS: list[types.Tool] = [
    types.Tool(
        name="browser_open",
        description="Open a web URL in Playwright headless browser and return page title and text excerpt.",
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
        description="Click an element matched by selector (optionally navigating to url first).",
        input_schema={
            "type": "object",
            "properties": {
                "selector": {"type": "string"},
                "url": {"type": "string"},
                "width": {"type": "integer", "minimum": 320, "maximum": 3840},
                "height": {"type": "integer", "minimum": 240, "maximum": 2160},
                "timeout_ms": {"type": "integer", "minimum": 250, "maximum": 300000},
            },
            "required": ["selector"],
        },
    ),
    types.Tool(
        name="browser_type",
        description="Fill text into an input selector and optionally press Enter (submit=true).",
        input_schema={
            "type": "object",
            "properties": {
                "selector": {"type": "string"},
                "text": {"type": "string"},
                "submit": {"type": "boolean"},
                "url": {"type": "string"},
                "width": {"type": "integer", "minimum": 320, "maximum": 3840},
                "height": {"type": "integer", "minimum": 240, "maximum": 2160},
                "timeout_ms": {"type": "integer", "minimum": 250, "maximum": 300000},
            },
            "required": ["selector", "text"],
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
        description="Close the Playwright browser session.",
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
    args, _unknown = parser.parse_known_args(argv)
    if args.user_data_dir:
        _STATE["user_data_dir"] = str(args.user_data_dir).strip()
    asyncio.run(_run())
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Local stdio MCP server for real browser automation via Playwright.

Exposes clean browser automation tools (`browser_open`, `browser_extract`,
`browser_click`, `browser_type`, `browser_screenshot`, `browser_close`) over the
Model Context Protocol (`stdio` transport) using locally installed Chromium /
Chrome / Edge — no Node `npx` dependency required.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Optional

import mcp.types as types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from urllib.parse import urlparse

from jarvis_one.platform.paths import DATA_DIR, REPO_ROOT

_STATE: dict[str, Any] = {"pw": None, "browser": None, "page": None}


def _validate_browser_url(url: str) -> Optional[str]:
    raw = str(url or "").strip()
    if not raw:
        return None
    parsed = urlparse(raw)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return f"disallowed URL scheme or invalid URL: {parsed.scheme or '<empty>'} (only http/https allowed)"
    return None


async def _ensure_page(width: int = 1280, height: int = 800) -> tuple[Any, Optional[str]]:
    existing = _STATE.get("page")
    if existing is not None:
        try:
            is_closed = existing.is_closed() if hasattr(existing, "is_closed") else False
            if not is_closed:
                await existing.set_viewport_size({"width": width, "height": height})
                return existing, None
        except Exception:  # noqa: BLE001
            pass
        await _close_browser()
    try:
        from playwright.async_api import async_playwright
    except Exception as exc:  # noqa: BLE001
        return None, f"playwright package unavailable: {exc}"

    try:
        pw = await async_playwright().start()
        browser = None
        last_err: Optional[Exception] = None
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
            await pw.stop()
            return None, f"could not launch Chromium/Chrome/Edge: {last_err}"
        try:
            page = await browser.new_page(viewport={"width": width, "height": height})
        except Exception as exc:  # noqa: BLE001
            try:
                await browser.close()
            except Exception:  # noqa: BLE001
                pass
            await pw.stop()
            return None, f"could not open browser page: {exc}"
        _STATE["pw"] = pw
        _STATE["browser"] = browser
        _STATE["page"] = page
        return page, None
    except Exception as exc:  # noqa: BLE001
        return None, f"browser startup failed: {exc}"


async def _close_browser() -> dict[str, Any]:
    page = _STATE.pop("page", None)
    browser = _STATE.pop("browser", None)
    pw = _STATE.pop("pw", None)
    _STATE.update({"pw": None, "browser": None, "page": None})
    for handle, method in ((page, "close"), (browser, "close"), (pw, "stop")):
        if handle is not None:
            try:
                await getattr(handle, method)()
            except Exception:  # noqa: BLE001
                pass
    return {"ok": True, "closed": True}


async def handle_browser_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "browser_close":
        return await _close_browser()

    width = max(320, min(int(args.get("width") or 1280), 3840))
    height = max(240, min(int(args.get("height") or 800), 2160))
    page, err = await _ensure_page(width=width, height=height)
    if page is None:
        return {"ok": False, "available": False, "error": err or "browser unavailable"}

    url = str(args.get("url") or "").strip()
    if url:
        url_err = _validate_browser_url(url)
        if url_err:
            return {"ok": False, "error": url_err}
        wait_until = str(args.get("wait_until") or "domcontentloaded")
        await page.goto(url, wait_until=wait_until, timeout=25_000)

    if name == "browser_open":
        if not url:
            return {"ok": False, "error": "url is required"}
        title = await page.title()
        text = await page.inner_text("body")
        return {
            "ok": True,
            "url": page.url,
            "title": title,
            "excerpt": str(text or "").strip()[:2500],
        }

    if name == "browser_extract":
        selector = str(args.get("selector") or "body").strip() or "body"
        max_chars = max(200, min(int(args.get("max_chars") or 4000), 12000))
        title = await page.title()
        loc = page.locator(selector)
        if await loc.count() > 1:
            blocks = []
            for i in range(await loc.count()):
                try:
                    blocks.append(await loc.nth(i).inner_text(timeout=10_000))
                except Exception:  # noqa: BLE001
                    continue
            text = "\n\n".join(blocks)
        else:
            text = await loc.first.inner_text(timeout=10_000)
        links = await page.eval_on_selector_all(
            "a[href]",
            "els => els.slice(0, 20).map(a => ({text: (a.innerText || '').trim().slice(0, 80), href: a.href}))",
        )
        return {
            "ok": True,
            "url": page.url,
            "title": title,
            "text": str(text or "").strip()[:max_chars],
            "links": links,
        }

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
            "properties": {"url": {"type": "string"}, "wait_until": {"type": "string"}},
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
            },
        },
    ),
    types.Tool(
        name="browser_click",
        description="Click an element matched by selector (optionally navigating to url first).",
        input_schema={
            "type": "object",
            "properties": {"selector": {"type": "string"}, "url": {"type": "string"}},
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
    try:
        async with stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())
    finally:
        await _close_browser()


def main() -> int:
    asyncio.run(_run())
    return 0


if __name__ == "__main__":
    sys.exit(main())

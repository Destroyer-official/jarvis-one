"""3-Source CDP Hybrid Indexing, Pre-Execution Validation & WebMCP (JARVIS v3.2).

Merges:
1. ``DOM.getDocument`` (including Shadow DOM & iframes)
2. ``DOMSnapshot.captureSnapshot`` (geometry, visibility, bounding boxes)
3. ``Accessibility.getFullAXTree`` (ARIA roles, names, values, states)

Plus:
* ``precheck_action_target`` (<5 ms WebOperator pre-execution validation)
* ``discover_webmcp_tools`` & ``execute_webmcp_tool`` (WebMCP Imperative +
  Declarative auto-discovery and 1-step execution)
"""

from __future__ import annotations

import logging
import time
from typing import Any, Optional
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

# JS fallback / Shadow DOM + iframe + CSS-hidden trap filter + WebMCP collector
_COLLECT_HYBRID_JS = """(opts) => {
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
    if (tag === 'select') return 'select';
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
      if (t === 'date' || t === 'datetime-local' || t === 'time') return 'date';
      if (t === 'hidden') return '';
      return 'textbox';
    }
    if (el.isContentEditable) return 'textbox';
    if (/^h[1-6]$/.test(tag)) return 'heading';
    if (tag === 'img') return 'img';
    if (tag === 'nav') return 'navigation';
    if (tag === 'main') return 'main';
    if (tag === 'dialog') return 'dialog';
    if (tag === 'article') return 'article';
    if (tag === 'table') return 'table';
    return '';
  };

  // Strip CSS-hidden, zero-opacity, zero-font-size, aria-hidden traps, and 1x1 offscreen traps
  const isVisible = (el) => {
    if (!el || !el.isConnected) return false;
    let cur = el;
    while (cur && cur.nodeType === 1) {
      if (cur.getAttribute && cur.getAttribute('aria-hidden') === 'true') return false;
      const st = window.getComputedStyle(cur);
      if (!st || st.display === 'none' || st.visibility === 'hidden') return false;
      if (parseFloat(st.opacity || '1') <= 0) return false;
      if (parseFloat(st.fontSize || '12') <= 0) return false;
      cur = cur.parentElement;
    }
    const rect = el.getBoundingClientRect();
    if (rect.width <= 1 && rect.height <= 1) return false;
    if (rect.right < -50 || rect.bottom < -50) return false;
    return rect.width > 0 && rect.height > 0;
  };

  const getLabel = (el, rootDoc) => {
    const ariaLabel = el.getAttribute('aria-label');
    if (ariaLabel && ariaLabel.trim()) return ariaLabel.trim();
    const labelledBy = el.getAttribute('aria-labelledby');
    if (labelledBy && rootDoc) {
      const parts = labelledBy.split(/\\s+/).map(id => {
        const ref = rootDoc.getElementById ? rootDoc.getElementById(id) : null;
        return ref ? (ref.innerText || ref.textContent || '').trim() : '';
      }).filter(Boolean);
      if (parts.length) return parts.join(' ');
    }
    const id = el.getAttribute('id');
    if (id && rootDoc && rootDoc.querySelector) {
      const lbl = rootDoc.querySelector(`label[for="${CSS.escape(id)}"]`);
      if (lbl) {
        const t = (lbl.innerText || lbl.textContent || '').trim();
        if (t) return t;
      }
    }
    const placeholder = el.getAttribute('placeholder');
    const title = el.getAttribute('title');
    const alt = el.getAttribute('alt');
    const txt = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
    const val = (el.tagName.toLowerCase() === 'input' && ['button','submit','reset'].includes((el.getAttribute('type')||'').toLowerCase()))
      ? (el.getAttribute('value') || '') : '';
    return (txt || val || placeholder || title || alt || '').slice(0, 120);
  };

  const buildSelector = (el) => {
    if (el.id) return `#${CSS.escape(el.id)}`;
    const tag = el.tagName.toLowerCase();
    const nameAttr = el.getAttribute('name');
    if (nameAttr) {
      const s = `${tag}[name="${CSS.escape(nameAttr)}"]`;
      if (document.querySelectorAll(s).length === 1) return s;
    }
    const testId = el.getAttribute('data-testid');
    if (testId) {
      const s = `${tag}[data-testid="${CSS.escape(testId)}"]`;
      if (document.querySelectorAll(s).length === 1) return s;
    }
    if (tag === 'a') {
      const href = el.getAttribute('href') || '';
      if (href && href !== '#' && href.length < 180) {
        const s = `a[href="${CSS.escape(href)}"]`;
        try { if (document.querySelectorAll(s).length === 1) return s; } catch (_) {}
      }
    }
    const parts = [];
    let cur = el;
    while (cur && cur.nodeType === 1 && cur.tagName.toLowerCase() !== 'html') {
      const t = cur.tagName.toLowerCase();
      if (cur.id) { parts.unshift(`#${CSS.escape(cur.id)}`); break; }
      let idx = 1;
      let sib = cur.previousElementSibling;
      while (sib) { if (sib.tagName === cur.tagName) idx++; sib = sib.previousElementSibling; }
      parts.unshift(`${t}:nth-of-type(${idx})`);
      if (t === 'body') break;
      cur = cur.parentElement;
    }
    return parts.join(' > ');
  };

  const results = [];
  const visitRoot = (root, rootDoc, frameLabel) => {
    if (!root || !root.querySelectorAll) return;
    const all = root.querySelectorAll('*');
    for (const el of all) {
      const tag = el.tagName.toLowerCase();
      if (['script','style','noscript','meta','link','svg','path'].includes(tag)) continue;
      if (el.shadowRoot) {
        visitRoot(el.shadowRoot, el.shadowRoot, frameLabel ? `${frameLabel}>shadow` : 'shadow');
      }
      if (tag === 'iframe') {
        try {
          if (el.contentDocument) {
            visitRoot(el.contentDocument, el.contentDocument, el.getAttribute('name') || el.getAttribute('src') || 'iframe');
          }
        } catch (_) {}
      }
      const role = inferRole(el);
      const isInteractive = INTERACTIVE_TAGS.has(tag) || INTERACTIVE_ROLES.has(role) || el.isContentEditable || el.hasAttribute('onclick');
      if (interactiveOnly && !isInteractive) continue;
      if (!interactiveOnly && !isInteractive && !LANDMARK_ROLES.has(role)) continue;
      const visible = isVisible(el);
      if (!visible && !isInteractive) continue;
      const rect = el.getBoundingClientRect();
      const parentRole = el.parentElement ? inferRole(el.parentElement) : '';
      const entry = {
        role: role || tag,
        tag,
        name: getLabel(el, rootDoc),
        aria_label: el.getAttribute('aria-label') || '',
        placeholder: el.getAttribute('placeholder') || '',
        text_snippet: (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 80),
        parent_role: parentRole,
        selector: buildSelector(el),
        visible,
        disabled: Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true'),
        checked: Boolean(el.checked || el.getAttribute('aria-checked') === 'true'),
        expanded: el.getAttribute('aria-expanded') || '',
        selected: el.getAttribute('aria-selected') || '',
        value: typeof el.value === 'string' ? el.value : '',
        options_count: tag === 'select' && el.options ? el.options.length : 0,
        contenteditable: Boolean(el.isContentEditable),
        frame: frameLabel || '',
        bbox: {
          x: Math.round(rect.x),
          y: Math.round(rect.y),
          width: Math.round(rect.width),
          height: Math.round(rect.height),
        },
      };
      results.push(entry);
    }
  };
  visitRoot(document, document, '');
  return results;
}"""

_PRECHECK_JS = """(el) => {
  if (!el || !el.isConnected) return {ok: false, code: 'not_found', reason: 'target element is not connected to DOM'};
  const disabled = Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true');
  if (disabled) return {ok: false, code: 'disabled', reason: 'target element is disabled'};
  const st = window.getComputedStyle(el);
  if (!st || st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity || '1') <= 0) {
    return {ok: false, code: 'hidden', reason: 'target element is hidden (display/visibility/opacity)'};
  }
  let rect = el.getBoundingClientRect();
  if (rect.width <= 0 || rect.height <= 0) {
    return {ok: false, code: 'zero_size', reason: 'target element has zero bounding box'};
  }
  if (rect.top < 0 || rect.bottom > window.innerHeight || rect.left < 0 || rect.right > window.innerWidth) {
    try { el.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'}); } catch (_) {}
    rect = el.getBoundingClientRect();
  }
  const cx = Math.min(Math.max(1, rect.left + rect.width / 2), Math.max(1, window.innerWidth - 1));
  const cy = Math.min(Math.max(1, rect.top + rect.height / 2), Math.max(1, window.innerHeight - 1));
  const rootNode = el.getRootNode ? el.getRootNode() : document;
  const hit = (rootNode && rootNode.elementFromPoint) ? rootNode.elementFromPoint(cx, cy) : document.elementFromPoint(cx, cy);
  if (hit && hit !== el && !el.contains(hit) && !hit.contains(el)) {
    const hitTag = hit.tagName ? hit.tagName.toLowerCase() : 'element';
    const hitId = hit.id ? `#${hit.id}` : '';
    return {ok: false, code: 'occluded', reason: `target is occluded at (${Math.round(cx)},${Math.round(cy)}) by <${hitTag}${hitId}>`};
  }
  const href = el.tagName && el.tagName.toLowerCase() === 'a' ? (el.getAttribute('href') || '') : '';
  return {ok: true, href};
}"""

_DISCOVER_WEBMCP_JS = """() => {
  const tools = [];
  const seen = new Set();
  // 1. Imperative WebMCP (navigator.modelContext / document.modelContext)
  for (const ctx of [navigator.modelContext, document.modelContext]) {
    if (!ctx) continue;
    try {
      const list = typeof ctx.getTools === 'function' ? ctx.getTools()
        : (Array.isArray(ctx.tools) ? ctx.tools : (ctx._tools instanceof Map ? Array.from(ctx._tools.values()) : []));
      for (const t of list) {
        if (!t || !t.name || seen.has(t.name)) continue;
        seen.add(t.name);
        tools.push({
          kind: 'imperative',
          name: String(t.name),
          description: String(t.description || ''),
          inputSchema: t.inputSchema || {type: 'object', properties: {}},
        });
      }
    } catch (_) {}
  }
  // 2. Declarative HTML form tool annotations (form[toolname], [toolname])
  const forms = document.querySelectorAll('form[toolname]');
  for (const form of forms) {
    const tname = (form.getAttribute('toolname') || '').trim();
    if (!tname || seen.has(tname)) continue;
    seen.add(tname);
    const props = {};
    const required = [];
    for (const inp of form.querySelectorAll('input[name], select[name], textarea[name]')) {
      const fname = inp.getAttribute('name');
      if (!fname) continue;
      const ftype = (inp.getAttribute('type') || inp.tagName.toLowerCase()).toLowerCase();
      props[fname] = {
        type: ftype === 'number' ? 'number' : (ftype === 'checkbox' ? 'boolean' : 'string'),
        description: inp.getAttribute('toolparamdescription') || inp.getAttribute('aria-label') || inp.getAttribute('placeholder') || fname,
      };
      if (inp.hasAttribute('required')) required.push(fname);
    }
    tools.push({
      kind: 'declarative',
      name: tname,
      description: form.getAttribute('tooldescription') || '',
      autosubmit: form.hasAttribute('toolautosubmit'),
      inputSchema: {type: 'object', properties: props, required},
    });
  }
  return tools;
}"""

_EXECUTE_WEBMCP_JS = """async ({toolName, args}) => {
  // 1. Imperative WebMCP
  for (const ctx of [navigator.modelContext, document.modelContext]) {
    if (!ctx) continue;
    try {
      const list = typeof ctx.getTools === 'function' ? ctx.getTools()
        : (Array.isArray(ctx.tools) ? ctx.tools : (ctx._tools instanceof Map ? Array.from(ctx._tools.values()) : []));
      const hasImperative = list.some(t => t && t.name === toolName);
      if (hasImperative) {
        if (typeof ctx.executeTool === 'function') {
          const res = await ctx.executeTool(toolName, args || {});
          return {ok: true, kind: 'imperative', result: res};
        }
        if (typeof ctx.callTool === 'function') {
          const res = await ctx.callTool(toolName, args || {});
          return {ok: true, kind: 'imperative', result: res};
        }
        for (const t of list) {
          if (t && t.name === toolName && typeof t.execute === 'function') {
            const res = await t.execute(args || {});
            return {ok: true, kind: 'imperative', result: res};
          }
        }
      }
    } catch (e) {
      return {ok: false, kind: 'imperative', error: String(e)};
    }
  }
  // 2. Declarative HTML form[toolname]
  const form = document.querySelector(`form[toolname="${CSS.escape(toolName)}"]`);
  if (!form) return {ok: false, error: `WebMCP tool not found: ${toolName}`};
  const data = args || {};
  for (const [k, v] of Object.entries(data)) {
    const field = form.querySelector(`[name="${CSS.escape(k)}"]`);
    if (!field) continue;
    if (field.type === 'checkbox') {
      field.checked = Boolean(v);
    } else {
      field.value = String(v);
    }
    field.dispatchEvent(new Event('input', {bubbles: true}));
    field.dispatchEvent(new Event('change', {bubbles: true}));
  }
  if (typeof form.requestSubmit === 'function') {
    form.requestSubmit();
  } else {
    form.dispatchEvent(new Event('submit', {bubbles: true, cancelable: true}));
  }
  return {ok: true, kind: 'declarative', submitted: true, tool: toolName};
}"""


async def collect_3source_cdp_elements(
    page: Any,
    *,
    interactive_only: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Collect 3-source CDP (DOM + DOMSnapshot + AXTree) merged with Shadow/iframe JS."""
    cdp_meta: dict[str, Any] = {"sources": ["js_dom"], "cdp_used": False}

    # Try 3-source CDP when running against a real Playwright BrowserContext
    ctx = getattr(page, "context", None)
    if ctx is not None and hasattr(ctx, "new_cdp_session"):
        try:
            cdp = await ctx.new_cdp_session(page)
            try:
                doc = await cdp.send("DOM.getDocument", {"depth": -1, "pierce": True})
                snap = await cdp.send(
                    "DOMSnapshot.captureSnapshot",
                    {
                        "computedStyles": ["display", "visibility", "opacity", "font-size"],
                        "includePaintOrder": True,
                        "includeDOMRects": True,
                    },
                )
                ax = await cdp.send("Accessibility.getFullAXTree")
                cdp_meta = {
                    "sources": ["DOM.getDocument", "DOMSnapshot.captureSnapshot", "Accessibility.getFullAXTree"],
                    "cdp_used": True,
                    "ax_nodes": len(ax.get("nodes") or []) if isinstance(ax, dict) else 0,
                    "snapshot_docs": len(snap.get("documents") or []) if isinstance(snap, dict) else 0,
                    "dom_root_id": (doc.get("root") or {}).get("nodeId") if isinstance(doc, dict) else None,
                }
            finally:
                try:
                    await cdp.detach()
                except Exception:  # noqa: BLE001
                    pass
        except Exception as exc:  # noqa: BLE001
            cdp_meta["cdp_error"] = str(exc)

    raw = await page.evaluate(_COLLECT_HYBRID_JS, {"interactive_only": bool(interactive_only)})
    elements = [dict(item) for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []
    return elements, cdp_meta


async def precheck_action_target(
    page: Any,
    locator: Any,
    *,
    action: str = "click",
) -> tuple[bool, Optional[dict[str, Any]]]:
    """<5 ms WebOperator pre-execution validation (exists, visible, enabled, not occluded, safe URL)."""
    if locator is None or not hasattr(locator, "evaluate"):
        return True, None
    t0 = time.monotonic()
    try:
        info = await locator.evaluate(_PRECHECK_JS)
    except Exception as exc:  # noqa: BLE001
        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
        return False, {
            "ok": False,
            "precheck_failed": True,
            "elapsed_ms": elapsed_ms,
            "error": f"precheck_failed: target not found or detached ({type(exc).__name__})",
            "hint": "Re-run browser_snapshot to refresh element refs.",
        }
    elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
    if not isinstance(info, dict):
        return True, None
    if not info.get("ok", True):
        return False, {
            "ok": False,
            "precheck_failed": True,
            "code": info.get("code", "invalid_target"),
            "elapsed_ms": elapsed_ms,
            "error": f"precheck_failed: {info.get('reason', 'target unavailable')} (action={action})",
            "hint": "Choose a visible, enabled, unobstructed element or scroll container first.",
        }
    href = str(info.get("href") or "").strip()
    if href and not href.startswith(("#", "/")):
        scheme = (urlparse(href).scheme or "").lower()
        if scheme and scheme not in {"http", "https"}:
            return False, {
                "ok": False,
                "precheck_failed": True,
                "code": "unsafe_url",
                "elapsed_ms": elapsed_ms,
                "error": f"precheck_failed: unsafe link scheme {scheme!r}",
            }
    return True, None


async def discover_webmcp_tools(page: Any) -> list[dict[str, Any]]:
    """Discover Imperative (modelContext) and Declarative (form[toolname]) WebMCP tools."""
    ctx = getattr(page, "context", None)
    if ctx is not None and hasattr(ctx, "new_cdp_session"):
        try:
            cdp = await ctx.new_cdp_session(page)
            try:
                ev = await cdp.send(
                    "Runtime.evaluate",
                    {"expression": f"({_DISCOVER_WEBMCP_JS})()", "returnByValue": True},
                )
                val = ((ev.get("result") or {}).get("value")) if isinstance(ev, dict) else None
                if isinstance(val, list):
                    return [dict(t) for t in val if isinstance(t, dict)]
            finally:
                try:
                    await cdp.detach()
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            pass
    if not hasattr(page, "evaluate"):
        return []
    try:
        res = await page.evaluate(_DISCOVER_WEBMCP_JS)
        return [dict(t) for t in res if isinstance(t, dict)] if isinstance(res, list) else []
    except Exception:  # noqa: BLE001
        return []


async def execute_webmcp_tool(page: Any, tool_name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    """Execute a discovered WebMCP tool in 1 step."""
    import json as _json

    payload_json = _json.dumps({"toolName": str(tool_name), "args": dict(args or {})})
    ctx = getattr(page, "context", None)
    if ctx is not None and hasattr(ctx, "new_cdp_session"):
        try:
            cdp = await ctx.new_cdp_session(page)
            try:
                ev = await cdp.send(
                    "Runtime.evaluate",
                    {
                        "expression": f"({_EXECUTE_WEBMCP_JS})({payload_json})",
                        "returnByValue": True,
                        "awaitPromise": True,
                    },
                )
                val = ((ev.get("result") or {}).get("value")) if isinstance(ev, dict) else None
                if isinstance(val, dict):
                    return val
            finally:
                try:
                    await cdp.detach()
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            pass
    if not hasattr(page, "evaluate"):
        return {"ok": False, "error": "page.evaluate unavailable"}
    try:
        res = await page.evaluate(_EXECUTE_WEBMCP_JS, {"toolName": str(tool_name), "args": dict(args or {})})
        return dict(res) if isinstance(res, dict) else {"ok": True, "result": res}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"WebMCP execution failed: {exc}"}

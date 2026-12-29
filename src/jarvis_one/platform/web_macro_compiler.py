"""Agentic Compilation + <1s Zero-Cost A11y Self-Healing (JARVIS v3.2).

Implements:
* Agentic Compilation (arXiv:2604.09718):
  Captures semantic step traces during successful browser workflows and compiles
  them into parameterized, SHA-256-signed deterministic JSON macros under
  ``skills/web_macros/<name>.json``, gated by the Anti-Misevolution filter.
  Auto-invalidates ``discover_tools`` cache so ``jarvis.call("web_macro.<name>", **params)``
  is immediately callable with 0 LLM calls.
* <1s Deterministic Zero-LLM Selector Self-Healing (arXiv:2603.20358):
  When a stored CSS/ref selector breaks during replay, captures the live A11y
  tree + interactive DOM, scores candidates deterministically using
  ``(role, RapidFuzz name similarity, aria_label, placeholder, tag, parent_role)``,
  and if best confidence >= 0.82 heals the selector live in <1,000 ms with 0 LLM
  calls, persists the healed selector + updated SHA-256 signature, and completes
  the macro. Escalates to UnifiedAgent ONLY if confidence < 0.82.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

from jarvis_one.desktop.browser_profiles import sanitize_profile_name
from jarvis_one.desktop.web_macros import (
    DEFAULT_WEB_MACROS_DIR,
    WebMacro,
    WebMacroStep,
    WebMacroStore,
    _render_template,
    _validate_http_url,
)
from jarvis_one.platform.injection_guard import scan_content

try:
    from rapidfuzz import fuzz as _rf_fuzz
except ImportError:  # pragma: no cover - fallback when rapidfuzz is absent
    _rf_fuzz = None

HEAL_CONFIDENCE_THRESHOLD = 0.82


def _sim(a: str, b: str) -> float:
    sa = str(a or "").strip().lower()
    sb = str(b or "").strip().lower()
    if not sa and not sb:
        return 1.0
    if not sa or not sb:
        return 0.0
    if sa == sb:
        return 1.0
    if _rf_fuzz is not None:
        return float(_rf_fuzz.WRatio(sa, sb)) / 100.0
    return float(difflib.SequenceMatcher(None, sa, sb).ratio())


@dataclass
class A11yFingerprint:
    role: str = ""
    name: str = ""
    aria_label: str = ""
    placeholder: str = ""
    tag: str = ""
    text_snippet: str = ""
    parent_role: str = ""

    def to_dict(self) -> dict[str, str]:
        return {k: str(v or "") for k, v in asdict(self).items() if v}

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> A11yFingerprint:
        d = dict(data or {})
        return cls(
            role=str(d.get("role") or "").strip().lower(),
            name=str(d.get("name") or "").strip(),
            aria_label=str(d.get("aria_label") or "").strip(),
            placeholder=str(d.get("placeholder") or "").strip(),
            tag=str(d.get("tag") or "").strip().lower(),
            text_snippet=str(d.get("text_snippet") or "").strip(),
            parent_role=str(d.get("parent_role") or "").strip().lower(),
        )


def compute_macro_sha256(payload: dict[str, Any]) -> str:
    """Compute canonical SHA-256 signature over macro definition (excluding sha256/stats)."""
    canonical = {
        "slug": payload.get("slug", ""),
        "name": payload.get("name", ""),
        "url": payload.get("url", ""),
        "params": list(payload.get("params") or []),
        "steps": list(payload.get("steps") or []),
    }
    raw = json.dumps(canonical, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def verify_macro_sha256(payload: dict[str, Any]) -> bool:
    """Verify macro SHA-256 signature if present."""
    sig = str(payload.get("sha256") or "").strip()
    if not sig:
        return True
    return sig == compute_macro_sha256(payload)


def score_a11y_candidate(
    fp: A11yFingerprint | dict[str, Any],
    cand: dict[str, Any],
) -> float:
    """Deterministic multi-feature A11y similarity score in [0.0, 1.0]."""
    target = fp if isinstance(fp, A11yFingerprint) else A11yFingerprint.from_dict(fp)
    c_role = str(cand.get("role") or "").strip().lower()
    c_name = str(cand.get("name") or cand.get("text_snippet") or "").strip()
    c_aria = str(cand.get("aria_label") or cand.get("name") or "").strip()
    c_placeholder = str(cand.get("placeholder") or "").strip()
    c_tag = str(cand.get("tag") or "").strip().lower()
    c_parent = str(cand.get("parent_role") or "").strip().lower()

    weights_total = 0.0
    score_sum = 0.0

    # Role match (0.28)
    if target.role:
        weights_total += 0.28
        if c_role == target.role:
            score_sum += 0.28
        elif target.role in {"textbox", "searchbox"} and c_role in {"textbox", "searchbox"}:
            score_sum += 0.20

    # Accessible name / text similarity (0.37)
    t_name = target.name or target.text_snippet
    if t_name:
        weights_total += 0.37
        score_sum += 0.37 * max(_sim(t_name, c_name), _sim(t_name, c_aria))

    # aria_label (0.15)
    if target.aria_label:
        weights_total += 0.15
        score_sum += 0.15 * _sim(target.aria_label, c_aria)

    # placeholder (0.08)
    if target.placeholder:
        weights_total += 0.08
        score_sum += 0.08 * _sim(target.placeholder, c_placeholder)

    # tag (0.06)
    if target.tag:
        weights_total += 0.06
        if c_tag == target.tag:
            score_sum += 0.06

    # parent_role (0.06)
    if target.parent_role:
        weights_total += 0.06
        if c_parent == target.parent_role:
            score_sum += 0.06

    if weights_total <= 0.0:
        return 0.0
    return round(min(1.0, score_sum / weights_total), 4)


def heal_selector_from_elements(
    fingerprint: A11yFingerprint | dict[str, Any],
    live_elements: list[dict[str, Any]],
    *,
    threshold: float = HEAL_CONFIDENCE_THRESHOLD,
) -> dict[str, Any]:
    """Deterministically heal a broken selector against live DOM+A11y elements (<1s, 0 LLM)."""
    t0 = time.monotonic()
    best_elem: Optional[dict[str, Any]] = None
    best_score = 0.0
    for elem in live_elements:
        if not isinstance(elem, dict) or not elem.get("selector"):
            continue
        sc = score_a11y_candidate(fingerprint, elem)
        if sc > best_score:
            best_score = sc
            best_elem = elem
    elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
    healed = bool(best_elem is not None and best_score >= threshold)
    return {
        "healed": healed,
        "confidence": best_score,
        "threshold": threshold,
        "elapsed_ms": elapsed_ms,
        "llm_calls": 0,
        "selector": str(best_elem.get("selector") or "") if healed and best_elem else "",
        "element": best_elem if healed else None,
    }


def _parameterize_value(val: str, params: dict[str, Any] | None) -> str:
    text = str(val or "")
    if not params or not text:
        return text
    out = text
    for pname, pval in params.items():
        if pval is None:
            continue
        sval = str(pval)
        if sval and sval in out:
            out = out.replace(sval, f"{{{pname}}}")
    return out


def compile_web_macro(
    name: str,
    trace: list[dict[str, Any]],
    *,
    params: dict[str, Any] | None = None,
    url: str = "",
    description: str = "",
    safety_blocked: bool = False,
    has_untrusted_injection: bool = False,
    macros_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Compile a verified browser trace into a signed 0-LLM JSON macro under ``skills/web_macros/``."""
    if safety_blocked:
        return {
            "ok": False,
            "blocked": True,
            "reason": "anti_misevolution_blocked: source run tripped a Decide security guard",
        }
    if has_untrusted_injection:
        return {
            "ok": False,
            "blocked": True,
            "reason": "anti_misevolution_blocked: untrusted prompt injection detected in source run",
        }
    if not trace:
        return {"ok": False, "error": "trace is empty; execute browser steps before compiling"}

    slug = sanitize_profile_name(name)
    start_url = str(url or "").strip()
    if not start_url:
        for item in trace:
            cand_url = str(item.get("url") or item.get("url_pattern") or "").strip()
            if cand_url:
                start_url = cand_url
                break
    if start_url:
        url_err = _validate_http_url(start_url)
        if url_err:
            return {"ok": False, "blocked": True, "reason": url_err}

    # Scan trace strings for injection attempts (Anti-Misevolution filter)
    for item in trace:
        for field_k in ("value", "text", "url", "selector"):
            raw_v = str(item.get(field_k) or "")
            if raw_v:
                report = scan_content(raw_v, origin="web_macro_trace")
                if report.flagged:
                    return {
                        "ok": False,
                        "blocked": True,
                        "reason": f"anti_misevolution_blocked: unsafe pattern in {field_k}",
                    }

    compiled_steps: list[dict[str, Any]] = []
    for item in trace:
        act = str(item.get("action") or "").strip().lower()
        if not act:
            continue
        fp = A11yFingerprint.from_dict(item.get("a11y_fingerprint") or item.get("fingerprint") or {})
        step_dict: dict[str, Any] = {
            "action": act,
            "selector": str(item.get("css_selector") or item.get("selector") or "").strip(),
            "role": fp.role or str(item.get("role") or ""),
            "name": fp.name or str(item.get("name") or ""),
            "label": fp.aria_label,
            "placeholder": fp.placeholder,
            "url": _parameterize_value(str(item.get("url") or ""), params),
            "value": _parameterize_value(str(item.get("value") if item.get("value") is not None else ""), params),
            "text": _parameterize_value(str(item.get("text") or ""), params),
            "key": str(item.get("key") or ""),
            "submit": bool(item.get("submit", False)),
            "a11y_fingerprint": fp.to_dict(),
        }
        # Strip empty keys except action
        step_dict = {k: v for k, v in step_dict.items() if v not in ("", False, None, {}) or k == "action"}
        compiled_steps.append(step_dict)

    if not compiled_steps:
        return {"ok": False, "error": "no compilable steps found in trace"}

    param_names = sorted(str(k) for k in (params or {}).keys())
    payload: dict[str, Any] = {
        "slug": slug,
        "name": str(name or slug),
        "description": str(description or f"Compiled 0-LLM web macro ({len(compiled_steps)} steps)"),
        "url": _parameterize_value(start_url, params),
        "params": param_names,
        "steps": compiled_steps,
        "created_at": time.time(),
        "updated_at": time.time(),
        "run_count": 0,
        "success_count": 0,
        "heal_count": 0,
        "metadata": {"compiler": "jarvis_v3.2", "llm_calls": 0},
    }
    payload["sha256"] = compute_macro_sha256(payload)

    base_dir = Path(macros_dir or DEFAULT_WEB_MACROS_DIR)
    base_dir.mkdir(parents=True, exist_ok=True)
    macro_path = base_dir / f"{slug}.json"
    macro_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    # Auto-invalidate discover_tools cache so jarvis.call("web_macro.<slug>", **params) is immediately live
    try:
        from jarvis_one.platform.universal_tools import invalidate_catalog_cache

        invalidate_catalog_cache()
    except Exception:  # noqa: BLE001
        pass

    return {
        "ok": True,
        "slug": slug,
        "tool_name": f"web_macro.{slug}",
        "path": str(macro_path),
        "step_count": len(compiled_steps),
        "params": param_names,
        "sha256": payload["sha256"],
        "llm_calls": 0,
    }


async def _collect_live_a11y_elements(page: Any) -> list[dict[str, Any]]:
    """Collect live interactive DOM+A11y elements from ``page`` for <1s self-healing."""
    from jarvis_one.platform.playwright_mcp import _collect_page_elements

    return await _collect_page_elements(page, interactive_only=True)


async def replay_compiled_macro(
    slug_or_path: str | Path,
    page: Any,
    *,
    variables: dict[str, Any] | None = None,
    timeout_ms: int = 1200,
    macros_dir: Optional[Path] = None,
    heal_threshold: float = HEAL_CONFIDENCE_THRESHOLD,
) -> dict[str, Any]:
    """Replay a compiled ``skills/web_macros/<slug>.json`` with <1s deterministic A11y self-healing."""
    started = time.monotonic()
    base_dir = Path(macros_dir or DEFAULT_WEB_MACROS_DIR)
    if isinstance(slug_or_path, Path) or str(slug_or_path).endswith(".json"):
        macro_path = Path(slug_or_path)
        slug = sanitize_profile_name(macro_path.stem)
    else:
        slug = sanitize_profile_name(str(slug_or_path))
        macro_path = base_dir / f"{slug}.json"

    if not macro_path.is_file():
        return {"ok": False, "error": f"web_macro not found: {slug}", "llm_calls": 0}

    payload = json.loads(macro_path.read_text(encoding="utf-8"))
    if not verify_macro_sha256(payload):
        return {
            "ok": False,
            "blocked": True,
            "error": f"web_macro {slug!r} failed SHA-256 integrity verification",
            "llm_calls": 0,
        }

    steps: list[dict[str, Any]] = list(payload.get("steps") or [])
    steps_executed = 0
    healed_steps: list[dict[str, Any]] = []
    default_timeout = max(100, int(timeout_ms))

    try:
        start_url = str(_render_template(payload.get("url") or "", variables))
        if start_url:
            url_err = _validate_http_url(start_url)
            if url_err:
                return {"ok": False, "fallback_needed": True, "error": url_err, "llm_calls": 0}
            current_url = str(getattr(page, "url", "") or "")
            if current_url != start_url:
                await page.goto(start_url, wait_until="domcontentloaded", timeout=max(default_timeout, 15_000))

        for idx, step in enumerate(steps):
            action = str(step.get("action") or "").strip().lower()
            selector = str(_render_template(step.get("selector") or "", variables)).strip()
            fp = A11yFingerprint.from_dict(step.get("a11y_fingerprint") or {
                "role": step.get("role", ""),
                "name": step.get("name", ""),
                "aria_label": step.get("label", ""),
                "placeholder": step.get("placeholder", ""),
            })

            if action in {"navigate", "goto"}:
                dest = str(_render_template(step.get("url") or step.get("value") or "", variables))
                url_err = _validate_http_url(dest)
                if url_err:
                    return {"ok": False, "fallback_needed": True, "error": url_err, "llm_calls": 0}
                await page.goto(dest, wait_until="domcontentloaded", timeout=max(default_timeout, 15_000))
                steps_executed += 1
                continue

            async def _exec_with_selector(sel: str) -> None:
                loc_group = page.locator(sel)
                loc = getattr(loc_group, "first", loc_group)
                if action == "click":
                    await loc.click(timeout=default_timeout)
                elif action in {"fill", "type"}:
                    val = str(_render_template(step.get("value") if step.get("value") not in (None, "") else step.get("text") or "", variables))
                    await loc.fill(val, timeout=default_timeout)
                    if step.get("submit"):
                        await loc.press("Enter")
                elif action in {"select", "select_option"}:
                    val = str(_render_template(step.get("value") or "", variables))
                    await loc.select_option(val, timeout=default_timeout)
                elif action == "press":
                    key = str(_render_template(step.get("key") or step.get("value") or "", variables))
                    await loc.press(key, timeout=default_timeout)
                else:
                    raise ValueError(f"unsupported macro step action: {action!r}")

            try:
                if not selector:
                    raise RuntimeError("missing_selector")
                # Fast existence check before waiting full timeout
                if hasattr(page, "evaluate"):
                    exists = await page.evaluate("(s) => Boolean(document.querySelector(s))", selector)
                    if not exists:
                        raise RuntimeError(f"selector_not_found: {selector}")
                await _exec_with_selector(selector)
            except Exception as exc:  # noqa: BLE001
                # Attempt <1s deterministic A11y self-healing (0 LLM calls)
                live_elements = await _collect_live_a11y_elements(page)
                heal_res = heal_selector_from_elements(fp, live_elements, threshold=heal_threshold)
                if not heal_res["healed"]:
                    elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
                    return {
                        "ok": False,
                        "slug": slug,
                        "llm_calls": 0,
                        "elapsed_ms": elapsed_ms,
                        "steps_executed": steps_executed,
                        "fallback_needed": True,
                        "escalate_to_agent": True,
                        "heal_confidence": heal_res["confidence"],
                        "heal_elapsed_ms": heal_res["elapsed_ms"],
                        "error": f"step {idx} failed ({exc}); A11y heal confidence {heal_res['confidence']} < {heal_threshold}",
                    }
                healed_sel = heal_res["selector"]
                await _exec_with_selector(healed_sel)
                # Persist healed selector + updated SHA-256
                step["selector"] = healed_sel
                if heal_res["element"]:
                    el = heal_res["element"]
                    step["a11y_fingerprint"] = A11yFingerprint(
                        role=str(el.get("role") or fp.role),
                        name=str(el.get("name") or fp.name),
                        aria_label=str(el.get("aria_label") or fp.aria_label),
                        placeholder=str(el.get("placeholder") or fp.placeholder),
                        tag=str(el.get("tag") or fp.tag),
                        text_snippet=str(el.get("text_snippet") or fp.text_snippet),
                        parent_role=str(el.get("parent_role") or fp.parent_role),
                    ).to_dict()
                payload["heal_count"] = int(payload.get("heal_count") or 0) + 1
                healed_steps.append({
                    "step_index": idx,
                    "old_selector": selector,
                    "new_selector": healed_sel,
                    "confidence": heal_res["confidence"],
                    "heal_ms": heal_res["elapsed_ms"],
                })

            steps_executed += 1

        payload["run_count"] = int(payload.get("run_count") or 0) + 1
        payload["success_count"] = int(payload.get("success_count") or 0) + 1
        payload["updated_at"] = time.time()
        payload["sha256"] = compute_macro_sha256(payload)
        macro_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

        elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
        return {
            "ok": True,
            "slug": slug,
            "llm_calls": 0,
            "elapsed_ms": elapsed_ms,
            "steps_executed": steps_executed,
            "total_steps": len(steps),
            "healed": bool(healed_steps),
            "healed_steps": healed_steps,
            "sha256": payload["sha256"],
            "fallback_needed": False,
        }
    except Exception as exc:  # noqa: BLE001
        elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
        return {
            "ok": False,
            "slug": slug,
            "llm_calls": 0,
            "elapsed_ms": elapsed_ms,
            "steps_executed": steps_executed,
            "fallback_needed": True,
            "escalate_to_agent": True,
            "error": f"{type(exc).__name__}: {exc}",
        }

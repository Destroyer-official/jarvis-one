"""Zero-LLM web macro crystallization & deterministic replay.

Stores verified recurring browser action sequences under
``skills/web_macros/<slug>.json`` using semantic ARIA role/name locators,
target URLs, and expected text assertions so repeated web workflows replay
deterministically with ``0`` LLM calls.

Safety guarantees:
* Slug validation reuses ``sanitize_profile_name`` to reject path traversal,
  separators, drive prefixes, null bytes, and Windows reserved device names.
* Deleting a macro file ALWAYS uses ``send2trash`` (never ``os.remove``,
  ``Path.unlink``, or ``shutil.rmtree``).
* ``navigate``/``goto`` steps only allow ``http`` / ``https`` URLs.
* If any locator or assertion fails during replay, ``replay_web_macro`` returns
  ``fallback_needed=True`` cleanly so the caller can fall back to the ARIA agent.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from jarvis_one.desktop.browser_profiles import sanitize_profile_name
from jarvis_one.platform.paths import REPO_ROOT

DEFAULT_WEB_MACROS_DIR = REPO_ROOT / "skills" / "web_macros"

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_VAR_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")
_ALLOWED_URL_SCHEMES = frozenset({"http", "https"})
_TRUTHY = frozenset({"true", "1", "yes", "on", "checked"})


def _validate_http_url(url: str) -> str | None:
    raw = str(url or "").strip()
    if not raw:
        return "URL is empty"
    parsed = urlparse(raw)
    if (parsed.scheme or "").lower() not in _ALLOWED_URL_SCHEMES or not parsed.netloc:
        return f"disallowed URL scheme or invalid URL: {parsed.scheme or '<empty>'}"
    return None


def _render_template(value: Any, variables: dict[str, Any] | None) -> Any:
    if not variables or not isinstance(value, str):
        return value
    return _VAR_RE.sub(
        lambda m: str(variables[m.group(1)]) if m.group(1) in variables else m.group(0),
        value,
    )


def _tokenize(text: str) -> set[str]:
    return {t for t in _TOKEN_RE.findall(str(text or "").lower()) if len(t) >= 2}


@dataclass
class WebMacroStep:
    """Single deterministic browser action using semantic role/name locators."""

    action: str
    role: str = ""
    name: str = ""
    label: str = ""
    placeholder: str = ""
    text: str = ""
    selector: str = ""
    value: str = ""
    url: str = ""
    key: str = ""
    expected_text: str = ""
    exact: bool = False
    submit: bool = False
    nth: int = 0
    timeout_ms: int = 5000

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v not in ("", False, None, 0) or k in ("action",)}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WebMacroStep:
        return cls(
            action=str(data.get("action") or "").strip().lower(),
            role=str(data.get("role") or "").strip(),
            name=str(data.get("name") or "").strip(),
            label=str(data.get("label") or "").strip(),
            placeholder=str(data.get("placeholder") or "").strip(),
            text=str(data.get("text") or ""),
            selector=str(data.get("selector") or "").strip(),
            value=str(data.get("value") if data.get("value") is not None else ""),
            url=str(data.get("url") or "").strip(),
            key=str(data.get("key") or "").strip(),
            expected_text=str(data.get("expected_text") or ""),
            exact=bool(data.get("exact", False)),
            submit=bool(data.get("submit", False)),
            nth=max(0, int(data.get("nth") or 0)),
            timeout_ms=max(100, int(data.get("timeout_ms") or 5000)),
        )


@dataclass
class WebMacro:
    """Crystallized zero-LLM web workflow stored under ``skills/web_macros/``."""

    slug: str
    name: str
    url: str
    steps: list[WebMacroStep] = field(default_factory=list)
    goal_patterns: list[str] = field(default_factory=list)
    expected_texts: list[str] = field(default_factory=list)
    description: str = ""
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    run_count: int = 0
    success_count: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "slug": sanitize_profile_name(self.slug),
            "name": self.name,
            "url": self.url,
            "goal_patterns": list(self.goal_patterns),
            "expected_texts": list(self.expected_texts),
            "description": self.description,
            "steps": [s.to_dict() for s in self.steps],
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "run_count": int(self.run_count),
            "success_count": int(self.success_count),
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WebMacro:
        raw_slug = str(data.get("slug") or data.get("name") or "").strip()
        slug = sanitize_profile_name(raw_slug)
        raw_steps = data.get("steps") or []
        steps = [
            s if isinstance(s, WebMacroStep) else WebMacroStep.from_dict(dict(s))
            for s in raw_steps
        ]
        now = time.time()
        return cls(
            slug=slug,
            name=str(data.get("name") or slug),
            url=str(data.get("url") or "").strip(),
            steps=steps,
            goal_patterns=[str(p) for p in (data.get("goal_patterns") or []) if str(p).strip()],
            expected_texts=[str(t) for t in (data.get("expected_texts") or []) if str(t).strip()],
            description=str(data.get("description") or ""),
            created_at=float(data.get("created_at") or now),
            updated_at=float(data.get("updated_at") or now),
            run_count=int(data.get("run_count") or 0),
            success_count=int(data.get("success_count") or 0),
            metadata=dict(data.get("metadata") or {}),
        )


class WebMacroStore:
    """Persistent JSON store for crystallized web macros under ``skills/web_macros/``."""

    def __init__(self, base_dir: Path | str | None = None) -> None:
        self.base_dir = Path(base_dir).resolve() if base_dir is not None else DEFAULT_WEB_MACROS_DIR.resolve()

    def _macro_path(self, slug: str) -> tuple[str, Path]:
        safe = sanitize_profile_name(slug)
        base = self.base_dir.resolve()
        candidate = (base / f"{safe}.json").resolve()
        try:
            rel = candidate.relative_to(base)
        except ValueError as exc:
            raise ValueError(f"resolved macro path escapes base dir: {slug!r}") from exc
        if len(rel.parts) != 1:
            raise ValueError(f"macro path must be a direct child of {base}: {slug!r}")
        return safe, candidate

    def save_macro(self, macro: WebMacro | dict[str, Any]) -> dict[str, Any]:
        """Validate and persist a web macro JSON file under ``skills/web_macros/``."""
        obj = macro if isinstance(macro, WebMacro) else WebMacro.from_dict(dict(macro))
        safe, path = self._macro_path(obj.slug)
        obj.slug = safe
        obj.updated_at = time.time()
        if obj.url:
            url_err = _validate_http_url(obj.url)
            if url_err:
                raise ValueError(url_err)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(obj.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        return {
            "ok": True,
            "slug": safe,
            "path": str(path),
            "step_count": len(obj.steps),
        }

    def load_macro(self, slug: str) -> WebMacro | None:
        """Load a macro by slug, returning ``None`` if it does not exist."""
        _safe, path = self._macro_path(slug)
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        return WebMacro.from_dict(data)

    def list_macros(self) -> list[dict[str, Any]]:
        """List metadata summaries for all saved macros under ``base_dir``."""
        if not self.base_dir.is_dir():
            return []
        items: list[dict[str, Any]] = []
        base = self.base_dir.resolve()
        for entry in sorted(base.glob("*.json"), key=lambda p: p.name.lower()):
            if not entry.is_file():
                continue
            try:
                resolved = entry.resolve()
                resolved.relative_to(base)
                data = json.loads(resolved.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    continue
                macro = WebMacro.from_dict({**data, "slug": data.get("slug") or entry.stem})
            except Exception:  # noqa: BLE001
                continue
            items.append(
                {
                    "slug": macro.slug,
                    "name": macro.name,
                    "url": macro.url,
                    "description": macro.description,
                    "goal_patterns": list(macro.goal_patterns),
                    "expected_texts": list(macro.expected_texts),
                    "step_count": len(macro.steps),
                    "run_count": macro.run_count,
                    "success_count": macro.success_count,
                    "path": str(resolved),
                }
            )
        return items

    def match_goal(
        self,
        goal: str,
        *,
        url: str | None = None,
        min_score: float = 0.5,
    ) -> WebMacro | None:
        """Match a natural-language user goal (and optional URL) to a saved macro."""
        goal_norm = str(goal or "").strip().lower()
        goal_tokens = _tokenize(goal_norm)
        if not goal_norm and not url:
            return None
        target_host = ""
        if url:
            try:
                target_host = (urlparse(url).hostname or "").lower()
            except Exception:  # noqa: BLE001
                target_host = ""

        best_score = 0.0
        best_macro: WebMacro | None = None
        for summary in self.list_macros():
            macro = self.load_macro(summary["slug"])
            if macro is None:
                continue
            score = 0.0
            candidates = [macro.name, macro.description, *macro.goal_patterns]
            for pat in candidates:
                pat_norm = str(pat or "").strip().lower()
                if not pat_norm:
                    continue
                if pat_norm == goal_norm:
                    score = max(score, 1.0)
                    continue
                if goal_norm and (pat_norm in goal_norm or goal_norm in pat_norm):
                    score = max(score, 0.8)
                    continue
                pat_tokens = _tokenize(pat_norm)
                if pat_tokens and goal_tokens:
                    overlap = len(pat_tokens & goal_tokens) / max(len(pat_tokens), 1)
                    if overlap > score:
                        score = overlap
            if target_host and macro.url:
                try:
                    macro_host = (urlparse(macro.url).hostname or "").lower()
                except Exception:  # noqa: BLE001
                    macro_host = ""
                if macro_host and macro_host == target_host and score > 0:
                    score = min(1.0, score + 0.15)
            if score >= min_score and score > best_score:
                best_score = score
                best_macro = macro
        return best_macro

    def delete_macro(self, slug: str) -> dict[str, Any]:
        """Move a saved macro JSON file to the OS Recycle Bin via ``send2trash``."""
        safe, path = self._macro_path(slug)
        if not path.exists():
            return {
                "ok": False,
                "deleted": False,
                "slug": safe,
                "path": str(path),
                "reason": "macro_not_found",
            }
        try:
            from send2trash import send2trash  # noqa: PLC0415
        except ImportError:
            return {
                "ok": False,
                "deleted": False,
                "available": False,
                "slug": safe,
                "path": str(path),
                "reason": "send2trash is not installed (refusing permanent deletion)",
            }
        send2trash(str(path))
        return {
            "ok": True,
            "deleted": True,
            "method": "send2trash",
            "slug": safe,
            "path": str(path),
        }


def _resolve_step_locator(page: Any, step: WebMacroStep, variables: dict[str, Any] | None) -> Any:
    """Resolve a step's semantic Playwright locator (role/name first)."""
    name = _render_template(step.name, variables) if step.name else ""
    label = _render_template(step.label, variables) if step.label else ""
    placeholder = _render_template(step.placeholder, variables) if step.placeholder else ""
    text = _render_template(step.text, variables) if step.text else ""
    selector = _render_template(step.selector, variables) if step.selector else ""

    if step.role:
        kwargs: dict[str, Any] = {}
        if name:
            kwargs["name"] = name
            if step.exact:
                kwargs["exact"] = True
        loc = page.get_by_role(step.role, **kwargs)
    elif label:
        loc = page.get_by_label(label, exact=step.exact)
    elif placeholder:
        loc = page.get_by_placeholder(placeholder, exact=step.exact)
    elif text:
        loc = page.get_by_text(text, exact=step.exact)
    elif selector:
        loc = page.locator(selector)
    else:
        raise ValueError(f"step action {step.action!r} is missing a semantic locator (role/label/placeholder/text/selector)")

    if step.nth and hasattr(loc, "nth"):
        return loc.nth(step.nth)
    return getattr(loc, "first", loc)


async def replay_web_macro(
    macro: WebMacro | dict[str, Any],
    page: Any,
    *,
    variables: dict[str, Any] | None = None,
    timeout_ms: int = 5000,
    store: WebMacroStore | None = None,
) -> dict[str, Any]:
    """Deterministically replay a crystallized ``WebMacro`` with ``0`` LLM calls.

    Returns ``{ok, llm_calls: 0, elapsed_ms, steps_executed, fallback_needed, error}``
    so callers can seamlessly fall back to the ARIA agent if a locator or
    expected text assertion breaks.
    """
    started = time.monotonic()
    obj = macro if isinstance(macro, WebMacro) else WebMacro.from_dict(dict(macro))
    steps_executed = 0
    default_timeout = max(100, int(timeout_ms))

    def _finish(ok: bool, *, fallback_needed: bool, error: str | None = None) -> dict[str, Any]:
        elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
        if store is not None:
            try:
                obj.run_count += 1
                if ok:
                    obj.success_count += 1
                store.save_macro(obj)
            except Exception:  # noqa: BLE001
                pass
        return {
            "ok": ok,
            "slug": obj.slug,
            "llm_calls": 0,
            "elapsed_ms": elapsed_ms,
            "steps_executed": steps_executed,
            "total_steps": len(obj.steps),
            "fallback_needed": fallback_needed,
            "error": error,
            "url": str(getattr(page, "url", "") or obj.url),
        }

    try:
        if obj.url:
            target_url = str(_render_template(obj.url, variables))
            url_err = _validate_http_url(target_url)
            if url_err:
                return _finish(False, fallback_needed=True, error=url_err)
            current_url = str(getattr(page, "url", "") or "")
            if current_url != target_url:
                await page.goto(target_url, wait_until="domcontentloaded", timeout=max(default_timeout, 15_000))

        for idx, step in enumerate(obj.steps):
            action = (step.action or "").strip().lower()
            step_timeout = max(100, int(step.timeout_ms or default_timeout))

            if action in {"navigate", "goto"}:
                dest = str(_render_template(step.url or step.value, variables))
                url_err = _validate_http_url(dest)
                if url_err:
                    return _finish(False, fallback_needed=True, error=f"step {idx}: {url_err}")
                await page.goto(dest, wait_until="domcontentloaded", timeout=max(step_timeout, 15_000))
            elif action == "click":
                loc = _resolve_step_locator(page, step, variables)
                await loc.click(timeout=step_timeout)
            elif action in {"fill", "type"}:
                loc = _resolve_step_locator(page, step, variables)
                val = str(_render_template(step.value if step.value != "" else step.text, variables))
                await loc.fill(val, timeout=step_timeout)
                if step.submit:
                    await loc.press("Enter")
            elif action in {"select", "select_option"}:
                loc = _resolve_step_locator(page, step, variables)
                val = str(_render_template(step.value, variables))
                await loc.select_option(val, timeout=step_timeout)
            elif action == "check":
                loc = _resolve_step_locator(page, step, variables)
                if hasattr(loc, "check"):
                    await loc.check(timeout=step_timeout)
                else:
                    val = str(_render_template(step.value, variables)).strip().lower()
                    await loc.set_checked(val in _TRUTHY if val else True, timeout=step_timeout)
            elif action == "uncheck":
                loc = _resolve_step_locator(page, step, variables)
                if hasattr(loc, "uncheck"):
                    await loc.uncheck(timeout=step_timeout)
                else:
                    await loc.set_checked(False, timeout=step_timeout)
            elif action == "press":
                key = str(_render_template(step.key or step.value, variables))
                if not key:
                    return _finish(False, fallback_needed=True, error=f"step {idx}: key is required")
                if step.role or step.label or step.placeholder or step.text or step.selector:
                    loc = _resolve_step_locator(page, step, variables)
                    await loc.press(key, timeout=step_timeout)
                else:
                    await page.keyboard.press(key)
            elif action in {"wait_for_text", "assert_text"}:
                needle = str(_render_template(step.expected_text or step.text or step.value, variables))
                if not needle:
                    return _finish(False, fallback_needed=True, error=f"step {idx}: expected text is required")
                if action == "wait_for_text" and hasattr(page, "get_by_text"):
                    await page.get_by_text(needle, exact=step.exact).first.wait_for(timeout=step_timeout)
                else:
                    body = str(await page.inner_text("body") or "")
                    if needle.lower() not in body.lower():
                        return _finish(
                            False,
                            fallback_needed=True,
                            error=f"step {idx}: expected text not found: {needle!r}",
                        )
            elif action == "assert_url_contains":
                needle = str(_render_template(step.value or step.url or step.expected_text, variables))
                current = str(getattr(page, "url", "") or "")
                if needle and needle.lower() not in current.lower():
                    return _finish(
                        False,
                        fallback_needed=True,
                        error=f"step {idx}: expected URL to contain {needle!r}, got {current!r}",
                    )
            else:
                return _finish(False, fallback_needed=True, error=f"step {idx}: unsupported action {action!r}")

            if step.expected_text and action not in {"wait_for_text", "assert_text", "assert_url_contains"}:
                needle = str(_render_template(step.expected_text, variables))
                body = str(await page.inner_text("body") or "")
                if needle.lower() not in body.lower():
                    return _finish(
                        False,
                        fallback_needed=True,
                        error=f"step {idx}: post-action expected text not found: {needle!r}",
                    )
            steps_executed += 1

        if obj.expected_texts:
            body = str(await page.inner_text("body") or "")
            body_low = body.lower()
            for expected in obj.expected_texts:
                needle = str(_render_template(expected, variables))
                if needle.lower() not in body_low:
                    return _finish(
                        False,
                        fallback_needed=True,
                        error=f"final expected text not found: {needle!r}",
                    )

        return _finish(True, fallback_needed=False, error=None)
    except Exception as exc:  # noqa: BLE001
        return _finish(False, fallback_needed=True, error=f"{type(exc).__name__}: {exc}")

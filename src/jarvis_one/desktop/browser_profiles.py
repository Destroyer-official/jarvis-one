"""Windows-safe persistent Playwright / Chromium browser profile manager.

Stores persistent Chromium user-data directories under
``data/browser_profiles/<sanitized_name>/`` (never committed to Git).

Safety & honesty guarantees:
* Strict profile name validation rejects path traversal (``..``, separators,
  drive letters, null bytes, and Windows reserved device names).
* Deleting an existing profile directory ALWAYS uses ``send2trash`` (never
  ``shutil.rmtree``). If ``send2trash`` is unavailable, deletion refuses
  loudly instead of hard-deleting user cookies/sessions.
* ``open_persistent_context`` / ``aopen_persistent_context`` lazily import
  Playwright and return an honest ``{"ok": False, "available": False, ...}``
  result when Playwright is not installed.
* ``build_mcp_args`` matches ``configs/mcp_servers.yaml``'s exact Playwright
  MCP flags (``["-m", "jarvis_one.platform.playwright_mcp"]``) and appends
  ``["--user-data-dir", "<profile_path>"]`` (for ``persistent`` mode) or
  ``["--cdp-endpoint", "<endpoint>"]`` (for ``cdp_attach`` mode).
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from jarvis_one.platform.paths import DATA_DIR

DEFAULT_PROFILES_DIR = DATA_DIR / "browser_profiles"
PROFILE_METADATA_FILE = ".jarvis_profile.json"
DEFAULT_VIEWPORT = (1440, 900)
DEFAULT_MCP_MODULE_ARGS = ("-m", "jarvis_one.platform.playwright_mcp")
BROWSER_SESSION_MODES = ("isolated", "persistent", "cdp_attach")
_ALLOWED_CDP_SCHEMES = frozenset({"http", "https", "ws", "wss"})
_CONTROL_OR_SPACE_RE = re.compile(r"[\s\x00-\x1f\x7f]")

#: Chromium / Chrome lock artifacts inside a persistent ``user_data_dir``.
CHROMIUM_LOCK_FILES = (
    "SingletonLock",
    "SingletonSocket",
    "SingletonCookie",
    "lockfile",
)

#: Windows reserved device base names (case-insensitive).
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)

_INVALID_CHARS_RE = re.compile(r"[^a-zA-Z0-9._-]+")
_WINDOWS_ABS_RE = re.compile(r"^[a-zA-Z]:")
_DEFAULT_LAUNCH_FLAGS = (
    "--disable-dev-shm-usage",
    "--no-first-run",
    "--no-default-browser-check",
)


def sanitize_profile_name(name: str) -> str:
    """Validate and normalize a browser profile name for Windows safety.

    Raises ``ValueError`` for empty names, path traversal attempts (``..``,
    ``/``, ``\\``), drive prefixes, null bytes, or Windows reserved device
    names. Benign spaces/punctuation are normalized to underscores.
    """
    if not isinstance(name, str):
        raise ValueError("profile name must be a string")
    if "\x00" in name:
        raise ValueError("profile name must not contain null bytes")
    raw = name.strip()
    if not raw:
        raise ValueError("profile name must not be empty")
    if raw in {".", ".."} or ".." in raw:
        raise ValueError(f"path traversal rejected in profile name: {name!r}")
    if "/" in raw or "\\" in raw:
        raise ValueError(f"path separators rejected in profile name: {name!r}")
    if ":" in raw or _WINDOWS_ABS_RE.match(raw):
        raise ValueError(f"drive or stream specifier rejected in profile name: {name!r}")

    cleaned = _INVALID_CHARS_RE.sub("_", raw).strip("._- ").lower()
    if not cleaned:
        raise ValueError(f"profile name contains no usable characters: {name!r}")
    if cleaned in {".", ".."} or ".." in cleaned:
        raise ValueError(f"path traversal rejected in profile name: {name!r}")
    if len(cleaned) > 64:
        cleaned = cleaned[:64].rstrip("._-")
    stem = cleaned.split(".", 1)[0]
    if stem in _WINDOWS_RESERVED_NAMES:
        raise ValueError(f"Windows reserved device name rejected: {name!r}")
    return cleaned


def validate_cdp_endpoint(endpoint: str) -> str:
    """Validate a Chrome DevTools Protocol (CDP) endpoint URL.

    Allows ``http``, ``https``, ``ws``, and ``wss`` schemes targeting either
    a loopback address or an explicit hostname with an optional valid port.
    Raises ``ValueError`` for invalid schemes, missing hosts, control
    characters, whitespace, or out-of-range ports.
    """
    if not isinstance(endpoint, str):
        raise ValueError("CDP endpoint must be a string")
    raw = endpoint.strip()
    if not raw:
        raise ValueError("CDP endpoint must not be empty")
    if _CONTROL_OR_SPACE_RE.search(raw):
        raise ValueError("CDP endpoint must not contain whitespace or control characters")
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme not in _ALLOWED_CDP_SCHEMES:
        raise ValueError(
            f"disallowed CDP endpoint scheme: {scheme or '<empty>'} (expected http, https, ws, or wss)"
        )
    hostname = parsed.hostname
    if not hostname:
        raise ValueError(f"CDP endpoint is missing a hostname: {endpoint!r}")
    # Accessing parsed.port validates integer conversion and range in stdlib.
    port = parsed.port
    if port is not None and not (1 <= port <= 65535):
        raise ValueError(f"CDP endpoint port out of range (1..65535): {port}")
    return raw


def _validate_viewport(viewport: tuple[int, int]) -> tuple[int, int]:
    if not isinstance(viewport, (tuple, list)) or len(viewport) != 2:
        raise ValueError("viewport must be a (width, height) pair")
    width, height = int(viewport[0]), int(viewport[1])
    if width < 320 or width > 3840 or height < 240 or height > 2160:
        raise ValueError(f"viewport out of range (320..3840 x 240..2160): {viewport!r}")
    return width, height


def _check_profile_lock(profile_dir: Path) -> dict[str, Any]:
    exists = profile_dir.is_dir()
    if not exists:
        return {
            "exists": False,
            "locked": False,
            "lock_files": [],
            "stale_lock_hint": None,
        }
    found: list[str] = []
    for filename in CHROMIUM_LOCK_FILES:
        candidate = profile_dir / filename
        # On Unix, Chromium creates SingletonLock as a dangling symlink, so
        # check lexists() instead of is_file()/exists().
        if os.path.lexists(candidate):
            found.append(filename)
    hint = None
    if found:
        hint = (
            "Chromium lock files are present. Close any running browser using "
            "this profile before deleting or opening another context."
        )
    return {
        "exists": True,
        "locked": bool(found),
        "lock_files": found,
        "stale_lock_hint": hint,
    }


def _read_metadata(profile_dir: Path) -> dict[str, Any]:
    meta_path = profile_dir / PROFILE_METADATA_FILE
    if not meta_path.is_file():
        return {}
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 - corrupt metadata should not crash listing
        return {}


class BrowserProfileManager:
    """Manage persistent Chromium profile directories safely on Windows/POSIX."""

    def __init__(self, base_dir: Path | str | None = None) -> None:
        self.base_dir = Path(base_dir).resolve() if base_dir is not None else DEFAULT_PROFILES_DIR.resolve()

    def _resolve_inside_base(self, sanitized_name: str) -> Path:
        base = self.base_dir.resolve()
        candidate = (base / sanitized_name).resolve()
        try:
            rel = candidate.relative_to(base)
        except ValueError as exc:
            raise ValueError(f"resolved profile path escapes base dir: {sanitized_name!r}") from exc
        if len(rel.parts) != 1:
            raise ValueError(f"profile path must be a direct child of {base}: {sanitized_name!r}")
        return candidate

    def get_profile_dir(self, profile_name: str, *, create: bool = False) -> Path:
        """Return the validated absolute directory for ``profile_name``."""
        safe = sanitize_profile_name(profile_name)
        profile_dir = self._resolve_inside_base(safe)
        if create:
            self.base_dir.mkdir(parents=True, exist_ok=True)
            profile_dir.mkdir(parents=True, exist_ok=True)
        return profile_dir

    def create_profile(
        self,
        profile_name: str,
        *,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create (or reuse) a persistent profile directory and record metadata."""
        safe = sanitize_profile_name(profile_name)
        profile_dir = self._resolve_inside_base(safe)
        existed = profile_dir.is_dir()
        self.base_dir.mkdir(parents=True, exist_ok=True)
        profile_dir.mkdir(parents=True, exist_ok=True)

        now = time.time()
        existing_meta = _read_metadata(profile_dir)
        meta: dict[str, Any] = {
            **existing_meta,
            "name": safe,
            "display_name": existing_meta.get("display_name") or profile_name.strip(),
            "created_at": existing_meta.get("created_at") or now,
            "updated_at": now,
        }
        if metadata:
            user_meta = dict(existing_meta.get("metadata") or {})
            user_meta.update(metadata)
            meta["metadata"] = user_meta
        meta_path = profile_dir / PROFILE_METADATA_FILE
        meta_path.write_text(json.dumps(meta, indent=2, sort_keys=True), encoding="utf-8")

        return {
            "ok": True,
            "name": safe,
            "path": str(profile_dir),
            "created": not existed,
            "lock_status": _check_profile_lock(profile_dir),
            "metadata": meta,
        }

    def list_profiles(self) -> list[dict[str, Any]]:
        """List all existing persistent browser profiles under ``base_dir``."""
        if not self.base_dir.is_dir():
            return []
        profiles: list[dict[str, Any]] = []
        base = self.base_dir.resolve()
        for entry in sorted(base.iterdir(), key=lambda p: p.name.lower()):
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            try:
                resolved = entry.resolve()
                resolved.relative_to(base)
            except ValueError:
                continue
            stat = entry.stat()
            profiles.append(
                {
                    "name": entry.name,
                    "path": str(resolved),
                    "lock_status": _check_profile_lock(resolved),
                    "metadata": _read_metadata(resolved),
                    "modified_at": stat.st_mtime,
                }
            )
        return profiles

    def lock_status(self, profile_name: str) -> dict[str, Any]:
        """Inspect Chromium lock artifacts for ``profile_name`` without modifying them."""
        safe = sanitize_profile_name(profile_name)
        profile_dir = self._resolve_inside_base(safe)
        status = _check_profile_lock(profile_dir)
        return {
            "name": safe,
            "path": str(profile_dir),
            **status,
        }

    def delete_profile(
        self,
        profile_name: str,
        *,
        allow_locked: bool = False,
    ) -> dict[str, Any]:
        """Move an existing profile directory to the OS Recycle Bin via ``send2trash``.

        Never calls ``shutil.rmtree``. Refuses locked profiles unless
        ``allow_locked=True``.
        """
        safe = sanitize_profile_name(profile_name)
        profile_dir = self._resolve_inside_base(safe)
        if not profile_dir.exists():
            return {
                "ok": False,
                "deleted": False,
                "name": safe,
                "path": str(profile_dir),
                "reason": "profile_not_found",
            }
        lock = _check_profile_lock(profile_dir)
        if lock["locked"] and not allow_locked:
            return {
                "ok": False,
                "deleted": False,
                "name": safe,
                "path": str(profile_dir),
                "reason": "profile_locked",
                "lock_files": lock["lock_files"],
            }
        try:
            from send2trash import send2trash  # noqa: PLC0415
        except ImportError:
            return {
                "ok": False,
                "deleted": False,
                "available": False,
                "name": safe,
                "path": str(profile_dir),
                "reason": "send2trash is not installed (refusing permanent deletion)",
            }
        send2trash(str(profile_dir))
        return {
            "ok": True,
            "deleted": True,
            "method": "send2trash",
            "name": safe,
            "path": str(profile_dir),
        }

    def build_playwright_launch_args(
        self,
        profile_name: str,
        *,
        headless: bool = True,
        viewport: tuple[int, int] = DEFAULT_VIEWPORT,
        extra_args: Sequence[str] = (),
    ) -> dict[str, Any]:
        """Build kwargs compatible with ``chromium.launch_persistent_context``."""
        width, height = _validate_viewport(viewport)
        profile_dir = self.get_profile_dir(profile_name, create=False)
        flags: list[str] = []
        seen: set[str] = set()
        for flag in (*_DEFAULT_LAUNCH_FLAGS, *extra_args):
            item = str(flag).strip()
            if item and item not in seen:
                flags.append(item)
                seen.add(item)
        return {
            "user_data_dir": str(profile_dir),
            "headless": bool(headless),
            "viewport": {"width": width, "height": height},
            "args": flags,
        }

    def build_mcp_args(
        self,
        profile_name: str | None = None,
        *,
        include_module: bool = True,
        mode: str | None = None,
        cdp_endpoint: str | None = None,
    ) -> list[str]:
        """Build Playwright MCP CLI args matching ``configs/mcp_servers.yaml``.

        Supports all three session modes:
        - ``isolated``: no profile or CDP flag (fresh ephemeral browser).
        - ``persistent`` (default when ``profile_name`` is passed): appends
          ``--user-data-dir <profile_dir>``.
        - ``cdp_attach``: appends ``--cdp-endpoint <validated_endpoint>``.
        """
        prefix = list(DEFAULT_MCP_MODULE_ARGS) if include_module else []
        resolved_mode = (mode or "").strip().lower()
        if not resolved_mode:
            if cdp_endpoint is not None and str(cdp_endpoint).strip():
                resolved_mode = "cdp_attach"
            elif profile_name is not None:
                resolved_mode = "persistent"
            else:
                resolved_mode = "isolated"
        if resolved_mode not in BROWSER_SESSION_MODES:
            raise ValueError(
                f"invalid browser session mode {mode!r}; expected one of {BROWSER_SESSION_MODES}"
            )
        if resolved_mode == "isolated":
            return prefix
        if resolved_mode == "cdp_attach":
            if cdp_endpoint is None:
                raise ValueError("cdp_endpoint is required for cdp_attach mode")
            endpoint = validate_cdp_endpoint(cdp_endpoint)
            return [*prefix, "--cdp-endpoint", endpoint]
        if profile_name is None:
            raise ValueError("profile_name is required for persistent mode")
        profile_dir = self.get_profile_dir(profile_name, create=False)
        return [*prefix, "--user-data-dir", str(profile_dir)]

    def attach_cdp(
        self,
        cdp_endpoint: str,
        *,
        timeout_ms: int = 15_000,
    ) -> dict[str, Any]:
        """Synchronously attach to an existing Chromium/Edge instance over CDP.

        Callers MUST disconnect by calling ``playwright.stop()`` only — never
        ``browser.close()`` — so the user's running browser stays intact.
        """
        endpoint = validate_cdp_endpoint(cdp_endpoint)
        try:
            from playwright.sync_api import sync_playwright  # noqa: PLC0415
        except ImportError as exc:
            return {
                "ok": False,
                "available": False,
                "mode": "cdp_attach",
                "cdp_endpoint": endpoint,
                "reason": f"playwright package is not installed: {exc}",
            }
        try:
            pw = sync_playwright().start()
            browser = pw.chromium.connect_over_cdp(endpoint, timeout=max(250, int(timeout_ms)))
            contexts = list(getattr(browser, "contexts", None) or [])
            context = contexts[0] if contexts else None
            return {
                "ok": True,
                "available": True,
                "mode": "cdp_attach",
                "cdp_endpoint": endpoint,
                "playwright": pw,
                "browser": browser,
                "context": context,
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "available": False,
                "mode": "cdp_attach",
                "cdp_endpoint": endpoint,
                "reason": f"could not connect over CDP: {exc}",
            }

    async def aattach_cdp(
        self,
        cdp_endpoint: str,
        *,
        timeout_ms: int = 15_000,
    ) -> dict[str, Any]:
        """Asynchronously attach to an existing Chromium/Edge instance over CDP.

        Callers MUST disconnect by calling ``await playwright.stop()`` only —
        never ``await browser.close()`` — so the user's running browser stays
        intact.
        """
        endpoint = validate_cdp_endpoint(cdp_endpoint)
        try:
            from playwright.async_api import async_playwright  # noqa: PLC0415
        except ImportError as exc:
            return {
                "ok": False,
                "available": False,
                "mode": "cdp_attach",
                "cdp_endpoint": endpoint,
                "reason": f"playwright package is not installed: {exc}",
            }
        try:
            pw = await async_playwright().start()
            browser = await pw.chromium.connect_over_cdp(endpoint, timeout=max(250, int(timeout_ms)))
            contexts = list(getattr(browser, "contexts", None) or [])
            context = contexts[0] if contexts else None
            return {
                "ok": True,
                "available": True,
                "mode": "cdp_attach",
                "cdp_endpoint": endpoint,
                "playwright": pw,
                "browser": browser,
                "context": context,
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "available": False,
                "mode": "cdp_attach",
                "cdp_endpoint": endpoint,
                "reason": f"could not connect over CDP: {exc}",
            }

    def open_persistent_context(
        self,
        profile_name: str,
        *,
        headless: bool = True,
        viewport: tuple[int, int] = DEFAULT_VIEWPORT,
        channel: str | None = None,
        extra_args: Sequence[str] = (),
    ) -> dict[str, Any]:
        """Synchronously launch a persistent Playwright Chromium context.

        Returns an honest unavailable dict when ``playwright`` is not installed.
        """
        try:
            from playwright.sync_api import sync_playwright  # noqa: PLC0415
        except ImportError as exc:
            return {
                "ok": False,
                "available": False,
                "reason": f"playwright package is not installed: {exc}",
            }
        profile_dir = self.get_profile_dir(profile_name, create=True)
        kwargs = self.build_playwright_launch_args(
            profile_name,
            headless=headless,
            viewport=viewport,
            extra_args=extra_args,
        )
        if channel:
            kwargs["channel"] = channel
        try:
            pw = sync_playwright().start()
            context = pw.chromium.launch_persistent_context(**kwargs)
            return {
                "ok": True,
                "available": True,
                "profile_dir": str(profile_dir),
                "playwright": pw,
                "context": context,
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "available": False,
                "profile_dir": str(profile_dir),
                "reason": f"could not launch persistent Chromium context: {exc}",
            }

    async def aopen_persistent_context(
        self,
        profile_name: str,
        *,
        headless: bool = True,
        viewport: tuple[int, int] = DEFAULT_VIEWPORT,
        channel: str | None = None,
        extra_args: Sequence[str] = (),
    ) -> dict[str, Any]:
        """Asynchronously launch a persistent Playwright Chromium context.

        Returns an honest unavailable dict when ``playwright`` is not installed.
        """
        try:
            from playwright.async_api import async_playwright  # noqa: PLC0415
        except ImportError as exc:
            return {
                "ok": False,
                "available": False,
                "reason": f"playwright package is not installed: {exc}",
            }
        profile_dir = self.get_profile_dir(profile_name, create=True)
        kwargs = self.build_playwright_launch_args(
            profile_name,
            headless=headless,
            viewport=viewport,
            extra_args=extra_args,
        )
        if channel:
            kwargs["channel"] = channel
        try:
            pw = await async_playwright().start()
            context = await pw.chromium.launch_persistent_context(**kwargs)
            return {
                "ok": True,
                "available": True,
                "profile_dir": str(profile_dir),
                "playwright": pw,
                "context": context,
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "available": False,
                "profile_dir": str(profile_dir),
                "reason": f"could not launch persistent Chromium context: {exc}",
            }

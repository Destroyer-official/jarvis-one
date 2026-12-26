"""Strictly scoped unattended temporary cleanup policy (Gap #5).

Allows unattended deletion (without interactive ``YES <code>`` approval) ONLY
when every target path in a delete step resolves canonically inside an explicit
JARVIS-owned temporary directory:

1. ``%TEMP%\\jarvis_*`` / ``tempfile.gettempdir()/jarvis_*``
2. ``<repo>/artifacts/pytest-ci-tmp*``

All other paths—including ``%TEMP%`` root itself, non-``jarvis_*`` temp files,
repo source files, user files, ``..`` traversals, and symlink/junction escapes—
are rejected so ``delete_only_approval`` and ``whatsapp.require_delete_approval``
remain strictly enforced. Every unattended temp cleanup is recorded via
``SecurityAuditLog``.
"""

from __future__ import annotations

import os
import re
import shlex
import tempfile
from pathlib import Path
from typing import Any, Mapping, Optional

from .auditlog import SecurityAuditLog
from .paths import LOG_DIR, REPO_ROOT

_DELETE_TOOL_NAMES = frozenset({"system.file_trash", "system.file_delete"})
_DELETE_TOOL_SUFFIXES = (".file_trash", ".file_delete")
_SHELL_TOOL_NAMES = frozenset({"system.shell", "system.launch"})
_ALLOWED_DELETE_VERBS = frozenset(
    {"rm", "rmdir", "rd", "del", "erase", "unlink", "remove-item", "ri"}
)
_SHELL_META_RE = re.compile(r"(&&|\|\||[;|&\n\r`<>]|\$\()")
_PWSH_ENV_RE = re.compile(r"\$env:([A-Za-z_][A-Za-z0-9_]*)", re.IGNORECASE)
_CMD_FLAG_RE = re.compile(r"^/[A-Za-z]{1,2}$")

_DEFAULT_AUDIT_LOG: Optional[SecurityAuditLog] = None


def _get_default_audit_log() -> SecurityAuditLog:
    global _DEFAULT_AUDIT_LOG
    if _DEFAULT_AUDIT_LOG is None:
        _DEFAULT_AUDIT_LOG = SecurityAuditLog(LOG_DIR / "security_audit.jsonl")
    return _DEFAULT_AUDIT_LOG


def _expand_path_vars(raw: str) -> str:
    expanded = _PWSH_ENV_RE.sub(
        lambda m: os.environ.get(m.group(1), m.group(0)),
        raw,
    )
    return os.path.expandvars(expanded)


def resolve_temp_candidate(path_str: str | Path) -> Optional[Path]:
    """Expand env vars and resolve ``path_str`` canonically (following symlinks/junctions)."""
    if not isinstance(path_str, (str, Path)):
        return None
    raw = str(path_str).strip()
    if not raw or "\x00" in raw or "*" in raw or "?" in raw:
        return None

    expanded = _expand_path_vars(raw)
    # Reject unexpanded env var placeholders (e.g. %UNKNOWN% or $env:UNKNOWN).
    if "%" in expanded or _PWSH_ENV_RE.search(expanded):
        return None

    candidate = Path(expanded)
    if not candidate.is_absolute():
        candidate = REPO_ROOT / candidate

    try:
        return candidate.resolve(strict=False)
    except (OSError, ValueError, RuntimeError):
        return None


def _temp_roots() -> list[Path]:
    roots: list[Path] = []
    seen: set[Path] = set()
    for raw_root in (tempfile.gettempdir(), os.environ.get("TEMP"), os.environ.get("TMP")):
        if not raw_root:
            continue
        try:
            resolved = Path(raw_root).resolve(strict=False)
        except (OSError, ValueError, RuntimeError):
            continue
        if resolved not in seen:
            seen.add(resolved)
            roots.append(resolved)
    return roots


def is_jarvis_scoped_temp_path(path_str: str | Path) -> bool:
    """Return True ONLY if ``path_str`` canonically resolves inside the JARVIS temp allowlist.

    Allowlist:
    - ``%TEMP%/jarvis_*`` (or ``tempfile.gettempdir()/jarvis_*``)
    - ``<repo>/artifacts/pytest-ci-tmp*``
    """
    resolved = resolve_temp_candidate(path_str)
    if resolved is None:
        return False

    for root in _temp_roots():
        try:
            rel = resolved.relative_to(root)
        except ValueError:
            continue
        if rel.parts and rel.parts[0].lower().startswith("jarvis_"):
            return True

    try:
        artifacts_root = (REPO_ROOT / "artifacts").resolve(strict=False)
        rel_art = resolved.relative_to(artifacts_root)
    except (OSError, ValueError, RuntimeError):
        rel_art = None

    if rel_art is not None and rel_art.parts and rel_art.parts[0].lower().startswith("pytest-ci-tmp"):
        return True

    return False


def _strip_matching_quotes(token: str) -> str:
    if len(token) >= 2 and token[0] == token[-1] and token[0] in ('"', "'"):
        return token[1:-1]
    return token


def _extract_shell_delete_targets(cmd: Any) -> list[str]:
    if isinstance(cmd, (list, tuple)):
        tokens = [str(x) for x in cmd if str(x).strip()]
        if any(_SHELL_META_RE.search(tok) for tok in tokens):
            return []
    else:
        cmd_str = str(cmd or "").strip()
        if not cmd_str or _SHELL_META_RE.search(cmd_str):
            return []
        try:
            raw_tokens = shlex.split(cmd_str, posix=(os.name != "nt"))
        except ValueError:
            return []
        tokens = [_strip_matching_quotes(t) for t in raw_tokens if t.strip()]

    if not tokens:
        return []

    verb = Path(tokens[0]).name.lower()
    if verb.endswith(".exe"):
        verb = verb[:-4]
    # Unwrap shell wrappers (`powershell -Command "..."`, `pwsh -c "..."`, `cmd /c ...`)
    # without loosening the shell metacharacter ban above.
    if verb in {"powershell", "pwsh"}:
        for i in range(1, len(tokens) - 1):
            if tokens[i].lower() in {"-command", "-c"}:
                inner = " ".join(tokens[i + 1 :]).strip()
                return _extract_shell_delete_targets(inner) if inner else []
        return []
    if verb == "cmd":
        for i in range(1, len(tokens) - 1):
            if tokens[i].lower() in {"/c", "/k"}:
                return _extract_shell_delete_targets(tokens[i + 1 :])
        return []
    if verb not in _ALLOWED_DELETE_VERBS:
        return []

    targets: list[str] = []
    for tok in tokens[1:]:
        if not tok:
            continue
        if tok.startswith("-"):
            lower_tok = tok.lower()
            if lower_tok.startswith(("-path=", "-literalpath=")):
                val = tok.split("=", 1)[1].strip()
                if val:
                    targets.append(_strip_matching_quotes(val))
            continue
        if _CMD_FLAG_RE.match(tok):
            continue
        targets.append(tok)

    return targets


def extract_delete_targets(step: Any) -> list[str]:
    """Extract target path strings from a delete ``WorklistStep`` (or step dict)."""
    if isinstance(step, Mapping):
        tool = str(step.get("tool") or "").strip().lower()
        args = step.get("arguments")
    else:
        tool = str(getattr(step, "tool", "") or "").strip().lower()
        args = getattr(step, "arguments", None)

    args_map: Mapping[str, Any] = args if isinstance(args, Mapping) else {}

    if tool in _DELETE_TOOL_NAMES or tool.endswith(_DELETE_TOOL_SUFFIXES):
        targets: list[str] = []
        for key in ("path", "target", "file_path"):
            val = args_map.get(key)
            if isinstance(val, (str, Path)) and str(val).strip():
                targets.append(str(val))
        for key in ("paths", "targets"):
            vals = args_map.get(key)
            if isinstance(vals, (list, tuple)):
                for item in vals:
                    if isinstance(item, (str, Path)) and str(item).strip():
                        targets.append(str(item))
        return targets

    if tool in _SHELL_TOOL_NAMES:
        cmd = args_map.get("command") or args_map.get("argv") or ""
        return _extract_shell_delete_targets(cmd)

    return []


def are_all_targets_jarvis_temp(step: Any) -> bool:
    """Return True ONLY when ``step`` is a delete step whose every target is JARVIS-scoped temp."""
    targets = extract_delete_targets(step)
    if not targets:
        return False
    return all(is_jarvis_scoped_temp_path(t) for t in targets)


def audit_unattended_temp_cleanup(
    step: Any,
    *,
    audit_log: Optional[SecurityAuditLog] = None,
) -> list[dict[str, Any]]:
    """Record every target path cleared by unattended temp cleanup via ``auditlog``."""
    targets = extract_delete_targets(step)
    if not targets:
        return []

    tool = (
        str(step.get("tool") or "temp_cleanup")
        if isinstance(step, Mapping)
        else str(getattr(step, "tool", "temp_cleanup") or "temp_cleanup")
    )
    log = audit_log or _get_default_audit_log()
    records: list[dict[str, Any]] = []
    for raw_target in targets:
        resolved = resolve_temp_candidate(raw_target)
        record = log.write(
            tool=tool,
            decision="allow_unattended_temp",
            source="temp_cleanup_policy",
            arguments={"path": str(resolved) if resolved is not None else raw_target},
            outcome="allowed",
            detail="unattended temp cleanup within JARVIS allowlist",
            scope="jarvis_temp_allowlist",
        )
        records.append(record)
    return records


_CACHE_DIR_NAMES = frozenset({
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".cache",
})
_CACHE_EXTS = frozenset({".pyc", ".pyo"})
_TEMP_EXTS = frozenset({".tmp", ".temp"})


def _all_temp_roots() -> list[Path]:
    """Return canonical roots for %TEMP%, %TMP%, tempfile.gettempdir(), and C:\\Windows\\Temp."""
    roots = _temp_roots()
    seen = set(roots)
    for extra in (r"C:\Windows\Temp", "/tmp"):
        try:
            resolved = Path(extra).resolve(strict=False)
        except (OSError, ValueError, RuntimeError):
            continue
        if resolved not in seen:
            seen.add(resolved)
            roots.append(resolved)
    return roots


def _is_within_temp_or_pytest_root(resolved: Path, *, treat_as_home: Optional[Path] = None) -> bool:
    """Return True when ``resolved`` is strictly inside %TEMP%, C:\\Windows\\Temp, or artifacts/pytest-ci-tmp*."""
    if treat_as_home is not None:
        try:
            home_res = treat_as_home.resolve(strict=False)
            if resolved == home_res or home_res in resolved.parents:
                return False
        except (OSError, ValueError, RuntimeError):
            pass
    for root in _all_temp_roots():
        try:
            rel = resolved.relative_to(root)
        except ValueError:
            continue
        if rel.parts:
            return True

    try:
        artifacts_root = (REPO_ROOT / "artifacts").resolve(strict=False)
        rel_art = resolved.relative_to(artifacts_root)
    except (OSError, ValueError, RuntimeError):
        rel_art = None
    if rel_art is not None and rel_art.parts and rel_art.parts[0].lower().startswith("pytest-ci-tmp"):
        return True
    return False


def _is_cache_or_build_junk(resolved: Path) -> bool:
    """Return True when ``resolved`` is cache/build junk (__pycache__, .pytest_cache, *.pyc, etc.)."""
    name_low = resolved.name.lower()
    if name_low in _CACHE_DIR_NAMES or resolved.suffix.lower() in _CACHE_EXTS:
        return True
    parts_low = [p.lower() for p in resolved.parts]
    if any(p in _CACHE_DIR_NAMES for p in parts_low):
        return True
    for i in range(len(parts_low) - 1):
        pair = (parts_low[i], parts_low[i + 1])
        if pair in {("node_modules", ".cache"), ("pip", "cache"), ("uv", "cache")}:
            return True
    if any(p in {"npm-cache", "_cacache", "pip-cache", "uv-cache"} for p in parts_low):
        return True
    return False


def _has_symlink_escape(raw_path: Path, resolved: Path) -> bool:
    """Return True if ``raw_path`` is a symlink/junction whose resolved target is outside temp/cache."""
    try:
        if raw_path.is_symlink():
            return not (_is_within_temp_or_pytest_root(resolved) or _is_cache_or_build_junk(resolved))
        # Also check parent components for junctions/symlinks on Windows
        cur = raw_path
        for _ in range(len(raw_path.parts)):
            if cur.is_symlink():
                return not (_is_within_temp_or_pytest_root(resolved) or _is_cache_or_build_junk(resolved))
            if cur.parent == cur:
                break
            cur = cur.parent
    except OSError:
        return True
    return False


def is_smart_delete_auto_approved_path(
    path_str: str | Path,
    *,
    treat_as_home: Optional[Path] = None,
) -> bool:
    """Smart-delete-only policy: auto-approve ONLY empty dirs, 0-byte files, cache junk, or canonical temp files."""
    if not isinstance(path_str, (str, Path)):
        return False
    raw = str(path_str).strip()
    if not raw or "\x00" in raw or "*" in raw or "?" in raw:
        return False

    expanded = _expand_path_vars(raw)
    if "%" in expanded or _PWSH_ENV_RE.search(expanded):
        return False

    raw_path = Path(expanded)
    if not raw_path.is_absolute():
        raw_path = REPO_ROOT / raw_path

    try:
        resolved = raw_path.resolve(strict=False)
    except (OSError, ValueError, RuntimeError):
        return False

    # Block symlink/junction escapes pointing outside temp/cache
    if _has_symlink_escape(raw_path, resolved):
        return False

    # Never auto-approve drive roots, repo root, or user home root
    try:
        if resolved.parent == resolved or resolved == REPO_ROOT.resolve(strict=False) or resolved == Path.home().resolve(strict=False):
            return False
    except OSError:
        return False

    # 1. Temp & scratch files strictly inside %TEMP%, C:\Windows\Temp, artifacts/pytest-ci-tmp*, or *.tmp/*.temp
    if _is_within_temp_or_pytest_root(resolved, treat_as_home=treat_as_home):
        return True
    if resolved.suffix.lower() in _TEMP_EXTS and not raw_path.is_symlink():
        return True

    # 2. Cache & build junk
    if _is_cache_or_build_junk(resolved):
        return True

    # 3. Empty directories (is_dir with 0 entries) or 0-byte files (is_file with st_size == 0)
    try:
        if resolved.is_symlink():
            return False
        if resolved.is_dir():
            return next(resolved.iterdir(), None) is None
        if resolved.is_file():
            return resolved.stat().st_size == 0
    except OSError:
        return False

    return False


def _expand_wildcard_targets(cmd_targets: list[str]) -> Optional[list[Path]]:
    """Expand wildcard patterns into concrete paths; returns None if a wildcard matches nothing or is invalid."""
    import glob

    expanded_paths: list[Path] = []
    for raw in cmd_targets:
        expanded = _expand_path_vars(raw)
        if "%" in expanded or _PWSH_ENV_RE.search(expanded):
            return None
        if "*" in expanded or "?" in expanded:
            p = Path(expanded)
            pattern = str(p if p.is_absolute() else (REPO_ROOT / p))
            matches = [Path(m) for m in glob.glob(pattern, recursive=False)]
            if not matches:
                return None
            expanded_paths.extend(matches)
        else:
            expanded_paths.append(Path(expanded))
    return expanded_paths


def are_all_targets_smart_delete_auto_approved(step: Any) -> bool:
    """Return True ONLY when every resolved target in ``step`` satisfies the smart-delete-only policy."""
    targets = extract_delete_targets(step)
    if not targets:
        return False
    resolved_targets = _expand_wildcard_targets(targets)
    if not resolved_targets:
        return False
    return all(is_smart_delete_auto_approved_path(t) for t in resolved_targets)


def audit_smart_delete_auto_approved(
    targets_or_step: Any,
    *,
    tool: str = "smart_delete",
    audit_log: Optional[SecurityAuditLog] = None,
) -> list[dict[str, Any]]:
    """Record every path auto-approved by smart_delete via ``SecurityAuditLog``."""
    if isinstance(targets_or_step, (list, tuple)):
        targets = [str(t) for t in targets_or_step if str(t).strip()]
        tool_name = tool
    else:
        targets = extract_delete_targets(targets_or_step)
        tool_name = (
            str(targets_or_step.get("tool") or tool)
            if isinstance(targets_or_step, Mapping)
            else str(getattr(targets_or_step, "tool", tool) or tool)
        )
    if not targets:
        return []
    log = audit_log or _get_default_audit_log()
    records: list[dict[str, Any]] = []
    for raw_target in targets:
        resolved = resolve_temp_candidate(raw_target)
        record = log.write(
            tool=tool_name,
            decision="allow_smart_delete",
            source="smart_delete_policy",
            arguments={"path": str(resolved) if resolved is not None else raw_target},
            outcome="allowed",
            detail="auto-approved under smart-delete-only policy (empty/cache/temp)",
            scope="smart_delete",
        )
        records.append(record)
    return records

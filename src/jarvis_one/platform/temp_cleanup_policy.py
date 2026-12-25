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

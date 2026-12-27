"""Pure path normalization, sensitivity checks, delete guards, and syntax validation for system_ops."""

from __future__ import annotations

import ast
import json
import os
import re
from pathlib import Path
from typing import Any, Optional

_PS_ENV_RE = re.compile(r"\$env:([A-Za-z_][A-Za-z0-9_]*)", re.IGNORECASE)


def _normalize_path_input(value: str) -> Path:
    raw = str(value or "").strip()
    raw = _PS_ENV_RE.sub(lambda m: os.environ.get(m.group(1), m.group(0)), raw)
    raw = os.path.expandvars(raw)
    if os.name != "nt" and ("\\" in raw):
        raw = raw.replace("\\", "/")
    if len(raw) == 2 and raw[0].isalpha() and raw[1] == ":":
        raw += "\\"
    return Path(raw).expanduser()


def _is_sensitive_path(path: Path) -> bool:
    name = path.name.lower()
    parts = {part.lower() for part in path.parts}
    if ".git" in parts or ".ssh" in parts or ("whatsapp" in parts and "auth" in parts):
        return True
    if name in {".env", ".env.local", "id_rsa", "id_ed25519"} or name.endswith((".pem", ".key", ".p12", ".pfx")):
        return True
    return False


_DELETE_CMD_RE = re.compile(
    r"\b(?:rm|del|erase|rmdir|rd|unlink|remove-item|shutil\.rmtree|send2trash)\b|os\.(?:remove|unlink)\(",
    re.IGNORECASE,
)


def is_delete_command(command: Any) -> bool:
    """Return True when a shell command string or argv invokes file/folder deletion."""
    if isinstance(command, (list, tuple)):
        text = " ".join(str(x) for x in command)
    else:
        text = str(command or "")
    return bool(_DELETE_CMD_RE.search(text))


def _validate_edited_syntax(path: Path, content: str) -> Optional[str]:
    """Validate syntax for .py, .json, and .yaml/.yml files; return error string or None."""
    suffix = path.suffix.lower()
    if suffix == ".py":
        import py_compile

        try:
            py_compile.compile(str(path), doraise=True)
        except (py_compile.PyCompileError, SyntaxError) as exc:
            return f"syntax validation failed for .py (rolled back): {exc}"
    elif suffix == ".json":
        try:
            json.loads(content)
        except json.JSONDecodeError as exc:
            return f"syntax validation failed for .json (rolled back): {exc}"
    elif suffix in {".yaml", ".yml"}:
        import yaml

        try:
            yaml.safe_load(content)
        except yaml.YAMLError as exc:
            return f"syntax validation failed for {suffix} (rolled back): {exc}"
    return None

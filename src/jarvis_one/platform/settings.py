"""
Settings loader.

One YAML file is the source of truth (`configs/jarvis.yaml`). Environment
variables can override any nested value using the `JARVIS__` prefix:

    JARVIS__GATEWAY__PORT=9000
    JARVIS__PROVIDERS__DEFAULT=ollama
"""

from __future__ import annotations

import copy
import math
import os
from pathlib import Path
from typing import Any, Mapping

import yaml

from .paths import CONFIG_DIR

DEFAULT_CONFIG_PATH = CONFIG_DIR / "jarvis.yaml"
ENV_PREFIX = "JARVIS__"


def _coerce(value: str) -> Any:
    """Best-effort conversion of environment strings to Python scalars.

    Non-string values pass through unchanged. Empty / whitespace-only
    strings become ``""`` (distinct from ``null`` -> ``None``). Strings
    that Python would parse as non-finite floats (``nan``/``inf``) or as
    underscore-grouped numbers (``1_000``) stay strings: in config those
    spellings are far more likely to be literal names/tokens than numbers.
    Other strings are returned verbatim (surrounding spaces preserved).
    """
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if not stripped:
        return ""
    lowered = stripped.lower()
    if lowered in {"true", "yes", "on"}:
        return True
    if lowered in {"false", "no", "off"}:
        return False
    if lowered in {"null", "none", "~"}:
        return None
    if "_" not in stripped:
        try:
            return int(stripped)
        except ValueError:
            pass
        try:
            number = float(stripped)
        except ValueError:
            return value
        return number if math.isfinite(number) else value
    return value


def deep_merge(base: dict, override: Mapping[str, Any]) -> dict:
    """Recursively merge `override` into a copy of `base`."""
    result = dict(base)
    for key, value in override.items():
        if isinstance(value, Mapping) and isinstance(result.get(key), Mapping):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def apply_env_overrides(
    config: dict, environ: Mapping[str, str] | None = None
) -> dict:
    """Apply `JARVIS__SECTION__KEY` environment overrides."""
    environ = os.environ if environ is None else environ
    # Deep copy: a shallow copy would let nested overrides mutate the
    # caller's config in place and share nested dicts with the result.
    result = copy.deepcopy(config)

    for key, raw in environ.items():
        if not key.startswith(ENV_PREFIX):
            continue
        parts = [part.lower() for part in key[len(ENV_PREFIX):].split("__") if part]
        if not parts:
            continue
        node = result
        for part in parts[:-1]:
            child = node.get(part)
            if not isinstance(child, dict):
                child = {}
                node[part] = child
            node = child
        node[parts[-1]] = _coerce(raw)

    return result


def load_settings(
    path: str | Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict:
    """Load settings from YAML, optional profile overlay, and apply env overrides."""
    config_path = Path(path) if path else DEFAULT_CONFIG_PATH
    if config_path.exists():
        with config_path.open("r", encoding="utf-8") as handle:
            loaded = yaml.safe_load(handle) or {}
        if not isinstance(loaded, dict):
            raise ValueError(f"Settings file must contain a mapping: {config_path}")
    else:
        loaded = {}

    env = os.environ if environ is None else environ
    app_cfg = loaded.get("app") if isinstance(loaded.get("app"), dict) else {}
    explicit_profile = str(env.get("JARVIS_PROFILE") or "").strip()
    default_profile = "" if env.get("PYTEST_CURRENT_TEST") else str(app_cfg.get("default_profile") or "").strip()
    profile = explicit_profile or default_profile
    if profile and path is None:
        profile_path = CONFIG_DIR / "profiles" / f"{profile}.yaml"
        if profile_path.is_file():
            with profile_path.open("r", encoding="utf-8") as handle:
                overlay = yaml.safe_load(handle) or {}
            if isinstance(overlay, dict):
                loaded = deep_merge(loaded, overlay)

    return apply_env_overrides(loaded, env)

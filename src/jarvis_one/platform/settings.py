"""
Settings loader.

One YAML file is the source of truth (`configs/jarvis.yaml`). Environment
variables can override any nested value using the `JARVIS__` prefix:

    JARVIS__GATEWAY__PORT=9000
    JARVIS__PROVIDERS__DEFAULT=ollama
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping

import yaml

from .paths import CONFIG_DIR

DEFAULT_CONFIG_PATH = CONFIG_DIR / "jarvis.yaml"
ENV_PREFIX = "JARVIS__"


def _coerce(value: str) -> Any:
    """Best-effort conversion of environment strings to Python scalars."""
    lowered = value.strip().lower()
    if lowered in {"true", "yes", "on"}:
        return True
    if lowered in {"false", "no", "off"}:
        return False
    if lowered in {"null", "none", "~"}:
        return None
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError:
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
    result = dict(config)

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
    """Load settings from YAML and apply environment overrides."""
    config_path = Path(path) if path else DEFAULT_CONFIG_PATH
    if config_path.exists():
        with config_path.open("r", encoding="utf-8") as handle:
            loaded = yaml.safe_load(handle) or {}
        if not isinstance(loaded, dict):
            raise ValueError(f"Settings file must contain a mapping: {config_path}")
    else:
        loaded = {}

    return apply_env_overrides(loaded, environ)

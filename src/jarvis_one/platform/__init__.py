"""Shared platform services for JARVIS ONE."""

from .events import Event, EventBus
from .paths import (
    ARTIFACTS_DIR,
    CONFIG_DIR,
    DATA_DIR,
    MODELS_DIR,
    PACKAGE_DIR,
    REPO_ROOT,
    ensure_runtime_dirs,
)
from .plugin import FunctionPlugin, JarvisPlugin, PluginContext, ToolSpec
from .registry import PluginRegistry
from .settings import load_settings

__all__ = [
    "ARTIFACTS_DIR",
    "CONFIG_DIR",
    "DATA_DIR",
    "MODELS_DIR",
    "PACKAGE_DIR",
    "REPO_ROOT",
    "Event",
    "EventBus",
    "FunctionPlugin",
    "JarvisPlugin",
    "PluginContext",
    "PluginRegistry",
    "ToolSpec",
    "ensure_runtime_dirs",
    "load_settings",
]

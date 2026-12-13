"""Selectable local chat backends (Ollama, kernel router, legacy models)."""

from .plugin import ModelBackendsPlugin, Plugin

__all__ = ["ModelBackendsPlugin", "Plugin"]

"""Burp Suite security plugin (scope-gated MCP bridge)."""

from .plugin import BurpSecurityPlugin, Plugin, classify_tool

__all__ = ["BurpSecurityPlugin", "Plugin", "classify_tool"]

"""Capability plugins for JARVIS ONE.

Each subpackage is discovered by `jarvis_one.platform.registry.PluginRegistry`.
A plugin must expose a concrete `JarvisPlugin` subclass in its `__init__` or a
module imported by discovery.
"""

from jarvis_one.platform.plugin import JarvisPlugin, PluginContext, ToolSpec

__all__ = ["JarvisPlugin", "PluginContext", "ToolSpec"]

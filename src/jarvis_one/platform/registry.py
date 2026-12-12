"""
Plugin registry and discovery.

Discovery is intentionally conservative: only modules inside
`jarvis_one.plugins` are imported, and only concrete `JarvisPlugin`
subclasses are registered.
"""

from __future__ import annotations

import importlib
import inspect
import logging
import pkgutil
from pathlib import Path
from typing import Iterable

from .plugin import JarvisPlugin, PluginContext, ToolSpec

logger = logging.getLogger(__name__)


class PluginRegistry:
    def __init__(self, context: PluginContext) -> None:
        self.context = context
        self._plugins: dict[str, JarvisPlugin] = {}
        self._tools: dict[str, ToolSpec] = {}
        self._failures: dict[str, str] = {}

    # ── registration ────────────────────────────────────────────────────────
    def register(self, plugin: JarvisPlugin) -> None:
        if plugin.name in self._plugins:
            # Same plugin re-exported via __init__ and plugin.py — skip quietly.
            return
        self._plugins[plugin.name] = plugin

    def discover(self, package: str = "jarvis_one.plugins") -> list[str]:
        """Import all plugin modules and register concrete plugin classes."""
        discovered: list[str] = []
        package_module = importlib.import_module(package)
        package_path = Path(package_module.__file__).resolve().parent

        for info in pkgutil.iter_modules([str(package_path)]):
            if info.name.startswith("_"):
                continue
            module_name = f"{package}.{info.name}"
            module = importlib.import_module(module_name)
            for _, candidate in inspect.getmembers(module, inspect.isclass):
                if (
                    issubclass(candidate, JarvisPlugin)
                    and candidate is not JarvisPlugin
                    and (
                        candidate.__module__ == module_name
                        or candidate.__module__.startswith(module_name + ".")
                    )
                ):
                    try:
                        plugin = candidate()
                    except TypeError:
                        logger.debug("Skipping %s (requires constructor args)", candidate)
                        continue
                    self.register(plugin)
                    if plugin.name not in discovered:
                        discovered.append(plugin.name)
        return discovered

    # ── lifecycle ───────────────────────────────────────────────────────────
    async def setup_all(self) -> None:
        for plugin in list(self._plugins.values()):
            try:
                await plugin.setup(self.context)
            except Exception as exc:  # noqa: BLE001 - one plugin must not kill the kernel
                self._failures[plugin.name] = f"setup: {exc}"
                logger.exception("Plugin setup failed: %s", plugin.name)

        for plugin in list(self._plugins.values()):
            if plugin.name in self._failures:
                continue
            for spec in plugin.tools():
                if spec.name in self._tools:
                    self._failures[plugin.name] = f"duplicate tool: {spec.name}"
                    logger.error("Duplicate tool %s from %s", spec.name, plugin.name)
                    break
                self._tools[spec.name] = spec

    async def teardown_all(self) -> None:
        for plugin in reversed(list(self._plugins.values())):
            try:
                await plugin.teardown()
            except Exception:  # noqa: BLE001
                logger.exception("Plugin teardown failed: %s", plugin.name)

    # ── introspection ───────────────────────────────────────────────────────
    @property
    def plugins(self) -> dict[str, JarvisPlugin]:
        return dict(self._plugins)

    @property
    def tools(self) -> dict[str, ToolSpec]:
        return dict(self._tools)

    @property
    def failures(self) -> dict[str, str]:
        return dict(self._failures)

    def status(self) -> list[dict[str, object]]:
        return [
            {
                "name": plugin.name,
                "version": plugin.version,
                "capabilities": list(plugin.capabilities),
                "tools": len(list(plugin.tools())),
                "ok": plugin.name not in self._failures,
                "error": self._failures.get(plugin.name),
            }
            for plugin in self._plugins.values()
        ]

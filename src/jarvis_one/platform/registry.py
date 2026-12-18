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
from typing import Any, Iterable

from .plugin import JarvisPlugin, PluginContext, ToolSpec

logger = logging.getLogger(__name__)


class PluginRegistry:
    def __init__(self, context: PluginContext) -> None:
        self.context = context
        self._discover_package = "jarvis_one.plugins"
        if getattr(context, "tool_resolver", None) is None:
            context.tool_resolver = self.ensure_tool
        if getattr(context, "tool_runner", None) is None:
            context.tool_runner = self.run_tool
        self._plugins: dict[str, JarvisPlugin] = {}
        self._tools: dict[str, ToolSpec] = {}
        self._failures: dict[str, str] = {}
        self._setup_done: set[str] = set()

    async def run_tool(self, tool_name: str, **kwargs: Any) -> Any:
        """Resolve `tool_name` (setting up its plugin) and call its handler.

        Only keyword arguments the handler accepts are forwarded, so callers
        such as the scheduler can pass `approved=True` uniformly; handlers
        that do not accept it simply ignore it.
        """
        spec = await self.ensure_tool(tool_name)
        if spec is None:
            raise KeyError(tool_name)
        params = inspect.signature(spec.handler).parameters
        if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
            call_kwargs = kwargs
        else:
            call_kwargs = {k: v for k, v in kwargs.items() if k in params}
        result = spec.handler(**call_kwargs)
        if inspect.isawaitable(result):
            result = await result
        return result

    # ── registration ────────────────────────────────────────────────────────
    def register(self, plugin: JarvisPlugin) -> None:
        if plugin.name in self._plugins:
            # Same plugin re-exported via __init__ and plugin.py — skip quietly.
            return
        self._plugins[plugin.name] = plugin

    def discover(self, package: str = "jarvis_one.plugins") -> list[str]:
        """Import all plugin modules and register concrete plugin classes."""
        self._discover_package = package
        discovered: list[str] = []
        package_module = importlib.import_module(package)
        package_path = Path(package_module.__file__).resolve().parent

        for info in pkgutil.iter_modules([str(package_path)]):
            if info.name.startswith("_"):
                continue
            module_name = f"{package}.{info.name}"
            try:
                module = importlib.import_module(module_name)
            except Exception as exc:  # noqa: BLE001 - one broken plugin must not hide the rest
                self._failures[info.name] = f"import: {exc}"
                logger.warning("Plugin import failed: %s: %s", module_name, exc)
                continue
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
    async def ensure_setup(self) -> None:
        """Set up any plugins that have not been initialised yet.

        Calling this repeatedly is cheap: successful plugins are bookmarked and
        failures are not retried until the registry is rebuilt. Heavy model
        downloads in `setup()` therefore stay on the first-use path instead of
        blocking gateway startup.
        """
        for name, plugin in list(self._plugins.items()):
            if name in self._setup_done or name in self._failures:
                continue
            try:
                await plugin.setup(self.context)
            except Exception as exc:  # noqa: BLE001 - one plugin must not kill the kernel
                self._failures[name] = f"setup: {exc}"
                logger.exception("Plugin setup failed: %s", name)
                continue

            registered = True
            for spec in plugin.tools():
                if spec.name in self._tools:
                    self._failures[name] = f"duplicate tool: {spec.name}"
                    logger.error("Duplicate tool %s from %s", spec.name, name)
                    registered = False
                    break
                self._tools[spec.name] = spec
            if registered:
                self._setup_done.add(name)

    async def setup_all(self) -> None:
        await self.ensure_setup()

    async def ensure_plugin(self, plugin_name: str) -> bool:
        """Set up a single registered plugin by name (registering its tools) if not yet set up."""
        if plugin_name in self._setup_done:
            return True
        if plugin_name in self._failures:
            return False
        plugin = self._plugins.get(plugin_name)
        if plugin is None:
            return False
        try:
            await plugin.setup(self.context)
        except Exception as exc:  # noqa: BLE001 - isolated per-plugin
            self._failures[plugin_name] = f"setup: {exc}"
            logger.exception("Plugin setup failed: %s", plugin_name)
            return False
        for spec in plugin.tools():
            if spec.name in self._tools:
                self._failures[plugin_name] = f"duplicate tool: {spec.name}"
                logger.error("Duplicate tool %s from %s", spec.name, plugin_name)
                return False
            self._tools[spec.name] = spec
        self._setup_done.add(plugin_name)
        return True

    def refresh_discovery(self) -> list[str]:
        """Re-scan plugin packages; return newly registered plugin names.

        Called automatically on a tool-name miss so plugins created at
        runtime by the forge become visible without a gateway restart.
        """
        importlib.invalidate_caches()
        before = set(self._plugins)
        discovered = self.discover(package=getattr(self, "_discover_package", "jarvis_one.plugins"))
        return [name for name in discovered if name not in before]

    async def ensure_tool(self, tool_name: str) -> ToolSpec | None:
        """Set up only the plugin that owns `tool_name`, then return the tool.

        This keeps first-use latency scoped: asking for `vision.detect` must
        not trigger a Whisper model download just because every plugin is
        registered in the same process.
        """
        if tool_name in self._tools:
            return self._tools[tool_name]

        spec = await self._ensure_tool_once(tool_name)
        if spec is not None:
            return spec
        # Miss: a plugin may have been created since startup (forge).
        if self.refresh_discovery():
            return await self._ensure_tool_once(tool_name)
        return None

    async def _ensure_tool_once(self, tool_name: str) -> ToolSpec | None:
        if tool_name in self._tools:
            return self._tools[tool_name]

        for name, plugin in list(self._plugins.items()):
            if name in self._failures:
                continue
            try:
                specs = list(plugin.tools())
            except Exception:  # noqa: BLE001
                continue
            if not any(spec.name == tool_name for spec in specs):
                continue
            if name not in self._setup_done:
                try:
                    await plugin.setup(self.context)
                except Exception as exc:  # noqa: BLE001
                    self._failures[name] = f"setup: {exc}"
                    logger.exception("Plugin setup failed: %s", name)
                    return None
                self._setup_done.add(name)
            for spec in specs:
                if spec.name not in self._tools:
                    self._tools[spec.name] = spec
            return self._tools.get(tool_name)
        return None

    async def teardown_all(self) -> None:
        for plugin in reversed(list(self._plugins.values())):
            try:
                await plugin.teardown()
            except Exception:  # noqa: BLE001
                logger.exception("Plugin teardown failed: %s", plugin.name)
        self._setup_done.clear()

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
        rows: list[dict[str, object]] = []
        for plugin in self._plugins.values():
            try:
                tool_count = len(list(plugin.tools()))
            except Exception as exc:  # noqa: BLE001 - status must not raise
                tool_count = -1
                logger.debug("tools() failed for %s: %s", plugin.name, exc)
            rows.append(
                {
                    "name": plugin.name,
                    "version": plugin.version,
                    "capabilities": list(plugin.capabilities),
                    "tools": tool_count,
                    "setup": plugin.name in self._setup_done,
                    "ok": plugin.name not in self._failures,
                    "error": self._failures.get(plugin.name),
                }
            )
        return rows

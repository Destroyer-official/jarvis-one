"""
Plugin SDK contract.

Every capability (voice, vision, research, security, automation) implements
`JarvisPlugin` and exposes `ToolSpec` entries. The kernel bridges those specs
into its existing ToolRegistry and MCP surface.
"""

from __future__ import annotations

import math
import socket
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Iterable, Optional

from .events import Event, EventBus

SAFETY_LEVELS = ("safe", "caution", "dangerous")


def probe_loopback_latency(port: int, *, timeout: float = 0.25) -> float:
    """Measure a TCP handshake to 127.0.0.1 without sending application data."""
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("port must be an integer from 1 to 65535")
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or not 0 < timeout <= 2.0
    ):
        raise ValueError("timeout must be greater than 0 and at most 2 seconds")

    started = time.perf_counter()
    with socket.create_connection(("127.0.0.1", port), timeout=float(timeout)):
        return (time.perf_counter() - started) * 1000.0


@dataclass
class ToolSpec:
    """A callable capability exposed to the agent and over MCP."""

    name: str
    description: str
    handler: Callable[..., Any | Awaitable[Any]]
    parameters: dict[str, Any] = field(default_factory=dict)
    safety: str = "safe"
    category: str = "general"
    # Optional versioned capability descriptor (CapabilitySpec or mapping).
    # When omitted, the capability registry uses its built-in descriptor table
    # or marks the tool as an explicit legacy adapter with a visible reason.
    capability: Any = None

    def __post_init__(self) -> None:
        if self.safety not in SAFETY_LEVELS:
            raise ValueError(
                f"Invalid safety level {self.safety!r}; expected one of {SAFETY_LEVELS}"
            )
        if self.capability is not None and not isinstance(self.capability, dict) and not hasattr(
            self.capability, "model_dump"
        ):
            raise TypeError(
                "ToolSpec.capability must be a CapabilitySpec instance or a mapping"
            )


@dataclass
class PluginContext:
    """Shared services injected into every plugin."""

    settings: dict[str, Any]
    events: EventBus
    memory: Any = None
    models: Any = None
    safety: Any = None
    logger: Any = None
    config: Any = None
    folder: Optional[str] = None
    # Set by PluginRegistry: resolve/execute another plugin's tool by name.
    # The scheduler plugin uses these to run stored jobs safely.
    tool_resolver: Any = None
    tool_runner: Any = None


class JarvisPlugin(ABC):
    """Base class for all JARVIS ONE plugins."""

    name: str = "unnamed"
    version: str = "0.0.0"
    capabilities: tuple[str, ...] = ()

    @abstractmethod
    async def setup(self, context: PluginContext) -> None:
        """Initialize resources and store the context."""

    @abstractmethod
    def tools(self) -> Iterable[ToolSpec]:
        """Return the tools this plugin exposes."""

    async def teardown(self) -> None:
        """Release resources. Optional."""

    async def handle_event(self, event: Event) -> None:
        """React to bus events. Optional."""


class FunctionPlugin(JarvisPlugin):
    """Convenience plugin wrapper for a single function or small test plugin."""

    def __init__(
        self,
        name: str,
        tools: Iterable[ToolSpec] = (),
        version: str = "0.0.0",
        capabilities: Iterable[str] = (),
    ) -> None:
        self.name = name
        self.version = version
        self.capabilities = tuple(capabilities)
        self._tools = list(tools)
        self.context: PluginContext | None = None

    async def setup(self, context: PluginContext) -> None:
        self.context = context

    def tools(self) -> Iterable[ToolSpec]:
        return list(self._tools)

"""
JARVIS ONE MCP server.

Exposes every plugin tool in the kernel registry over the Model Context
Protocol (stdio by default, streamable HTTP with `--transport http`):

    jarvis mcp                       # stdio (for local MCP clients)
    jarvis-mcp --transport http --port 8765

Tool definitions come from each plugin's declared `ToolSpec`s without
setting plugins up; calling a tool lazily sets up only its owning plugin
(the same `ensure_tool` path the gateway uses).

Safety policy: `dangerous` tools are refused unless the server process
was started with `JARVIS_MCP_ALLOW_DANGEROUS=1`. `caution`/`safe` tools
receive exactly the arguments the MCP client sent — including an explicit
`approved: true` when the client chooses to pass one — so the plugin's
own approval gates remain the enforcement point.

The legacy `tools/mcp_tool_server.py` used the pre-2.0 decorator API and
is superseded by this module.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from typing import Any, Optional

logger = logging.getLogger("jarvis_one.platform.mcp_server")

_ALLOW_DANGEROUS_ENV = "JARVIS_MCP_ALLOW_DANGEROUS"
_TRUE = {"1", "true", "yes", "on"}


def allow_dangerous_from_env(env: Any = None) -> bool:
    env = os.environ if env is None else env
    return str(env.get(_ALLOW_DANGEROUS_ENV, "")).strip().lower() in _TRUE


def build_tool_definitions(registry: Any) -> list[dict[str, Any]]:
    """Collect MCP tool definitions from every discovered plugin (no setup)."""
    definitions: list[dict[str, Any]] = []
    for plugin_name, plugin in registry.plugins.items():
        try:
            specs = list(plugin.tools())
        except Exception as exc:  # noqa: BLE001
            logger.warning("MCP: could not list tools for %s: %s", plugin_name, exc)
            continue
        for spec in specs:
            params = spec.parameters if isinstance(spec.parameters, dict) else {}
            schema = params if params.get("type") else {"type": "object", "properties": {}}
            definitions.append(
                {
                    "name": spec.name,
                    "description": spec.description or spec.name,
                    "inputSchema": schema,
                    "safety": spec.safety,
                    "plugin": plugin_name,
                }
            )
    definitions.sort(key=lambda d: d["name"])
    return definitions


async def call_tool_by_name(
    registry: Any,
    name: str,
    arguments: Optional[dict[str, Any]] = None,
    *,
    allow_dangerous: bool = False,
) -> dict[str, Any]:
    """Execute one tool through the registry with the MCP safety policy."""
    spec = await registry.ensure_tool(name)
    if spec is None:
        return {"allowed": False, "error": f"unknown tool {name!r}", "tool": name}
    if spec.safety == "dangerous" and not allow_dangerous:
        return {
            "allowed": False,
            "decision": "blocked_policy",
            "reason": "dangerous tools are refused over MCP unless the server was started with JARVIS_MCP_ALLOW_DANGEROUS=1",
            "tool": name,
            "safety": spec.safety,
        }
    args = dict(arguments or {})
    try:
        result = await registry.run_tool(name, **args)
    except Exception as exc:  # noqa: BLE001
        return {"allowed": False, "error": f"{type(exc).__name__}: {exc}", "tool": name, "safety": spec.safety}
    if isinstance(result, dict):
        payload = dict(result)
        payload.setdefault("tool", name)
        payload.setdefault("safety", spec.safety)
        return payload
    return {"tool": name, "safety": spec.safety, "result": result}


def build_server(registry: Any, *, allow_dangerous: bool = False) -> Any:
    """Build the low-level MCP Server bound to a registry (SDK 2.x API)."""
    import mcp.types as types
    from mcp.server.lowlevel import Server

    async def on_list_tools(ctx: Any, params: Any) -> Any:
        refresh = getattr(registry, "refresh_discovery", None)
        if callable(refresh):
            try:
                refresh()
            except Exception as exc:  # noqa: BLE001
                logger.debug("MCP rediscovery failed: %s", exc)
        definitions = build_tool_definitions(registry)
        return types.ListToolsResult(
            tools=[
                types.Tool(
                    name=d["name"],
                    description=d["description"],
                    input_schema=d["inputSchema"],
                )
                for d in definitions
            ]
        )

    async def on_call_tool(ctx: Any, params: Any) -> Any:
        arguments = getattr(params, "arguments", None) or {}
        payload = await call_tool_by_name(
            registry, params.name, dict(arguments), allow_dangerous=allow_dangerous
        )
        is_error = bool(payload.get("error")) if isinstance(payload, dict) else False
        return types.CallToolResult(
            content=[
                types.TextContent(
                    type="text",
                    text=json.dumps(payload, default=str),
                )
            ],
            structured_content=payload if isinstance(payload, dict) else {"result": payload},
            is_error=is_error,
        )

    from jarvis_one import __version__

    return Server(
        "jarvis-one",
        version=__version__,
        on_list_tools=on_list_tools,
        on_call_tool=on_call_tool,
    )


def make_registry() -> Any:
    """Registry for the server process: settings + router, lazy plugins, no memory boot."""
    from jarvis_one.platform.events import EventBus
    from jarvis_one.platform.model_router import ModelRouter
    from jarvis_one.platform.plugin import PluginContext
    from jarvis_one.platform.registry import PluginRegistry
    from jarvis_one.platform.settings import load_settings

    settings = load_settings()
    ctx = PluginContext(settings=settings, events=EventBus(), models=ModelRouter(settings))
    registry = PluginRegistry(ctx)
    registry.discover()
    return registry


async def _run_stdio(server: Any) -> None:
    from mcp.server.stdio import stdio_server

    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jarvis-mcp", description="JARVIS ONE MCP server")
    parser.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)

    try:
        import mcp.types  # noqa: F401
    except ImportError as exc:
        print(f"mcp SDK is not installed: {exc}", file=sys.stderr)
        return 2

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    allow_dangerous = allow_dangerous_from_env()
    registry = make_registry()
    server = build_server(registry, allow_dangerous=allow_dangerous)
    definitions = build_tool_definitions(registry)
    logger.info(
        "JARVIS ONE MCP serving %d tools (transport=%s, allow_dangerous=%s)",
        len(definitions), args.transport, allow_dangerous,
    )

    if args.transport == "stdio":
        asyncio.run(_run_stdio(server))
        return 0

    import uvicorn

    app = server.streamable_http_app(host=args.host)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

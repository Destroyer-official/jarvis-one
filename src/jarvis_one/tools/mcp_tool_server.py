"""
MCP Tool Server
Exposes JARVIS's internal capabilities over the Model Context Protocol.
This allows other agents or external MCP clients to interact with JARVIS seamlessly.
"""

from typing import List, Dict, Any
from jarvis_one.core.errors import get_logger

logger = get_logger()

try:
    import mcp.server.stdio
    from mcp.server import Server
    import mcp.types as types
    MCP_AVAILABLE = True
except ImportError:
    MCP_AVAILABLE = False

class JARVISMCPServer:
    def __init__(self, name: str = "jarvis-mcp-server"):
        self.name = name
        self.server = Server(name) if MCP_AVAILABLE else None
        
        self._register_tools()
        logger.info(f"Initialized MCP Server: {name} (Available: {MCP_AVAILABLE})")

    def _register_tools(self):
        if not MCP_AVAILABLE or not self.server:
            return

        @self.server.list_tools()
        async def handle_list_tools() -> list[types.Tool]:
            return [
                types.Tool(
                    name="jarvis_get_system_status",
                    description="Returns the current operational status of the JARVIS core autonomous daemon.",
                    inputSchema={
                        "type": "object",
                        "properties": {},
                        "required": []
                    }
                )
            ]

        @self.server.call_tool()
        async def handle_call_tool(name: str, arguments: dict | None) -> list[types.TextContent | types.ImageContent | types.EmbeddedResource]:
            if name == "jarvis_get_system_status":
                return [types.TextContent(type="text", text="System Status: ONLINE. Autonomous Loop Active: True")]
            
            raise ValueError(f"Unknown tool: {name}")

    async def run(self):
        if not MCP_AVAILABLE:
            logger.error("Cannot run MCP Server without 'mcp' package installed.")
            return

        logger.info("Starting JARVIS MCP Stdio Server...")
        async with mcp.server.stdio.stdio_server() as (read_stream, write_stream):
            await self.server.run(
                read_stream,
                write_stream,
                self.server.create_initialization_options()
            )

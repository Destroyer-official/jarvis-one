"""
Fixture MCP server over legacy SSE transport (for Burp-client tests).

Serves the real JARVIS tool registry (platform/mcp_server.build_server)
over SSE at /sse with the message endpoint at /messages/, so the
security_burp plugin's MCPSSEClient can be exercised against a genuine
SDK 2.x SSE server without needing Burp Suite itself.

Usage: python scripts/dev/mcp_sse_fixture_server.py [port]
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))


async def main() -> None:
    import uvicorn
    from mcp.server.sse import SseServerTransport

    from jarvis_one.platform.mcp_server import build_server, make_registry

    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8791
    registry = make_registry()
    server = build_server(registry)
    transport = SseServerTransport("/messages/")

    async def app(scope, receive, send):  # noqa: ANN001 - raw ASGI
        if scope["type"] != "http":
            return
        path = scope.get("path", "")
        if path == "/sse":
            async with transport.connect_sse(scope, receive, send) as streams:
                await server.run(
                    streams[0], streams[1], server.create_initialization_options()
                )
        elif path.startswith("/messages"):
            await transport.handle_post_message(scope, receive, send)
        else:
            await send(
                {
                    "type": "http.response.start",
                    "status": 404,
                    "headers": [[b"content-type", b"text/plain"]],
                }
            )
            await send({"type": "http.response.body", "body": b"not found"})

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    await uvicorn.Server(config).serve()


if __name__ == "__main__":
    asyncio.run(main())

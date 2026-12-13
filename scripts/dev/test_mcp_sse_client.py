"""
End-to-end check for `platform/mcp_client.py` without Burp Suite.

Starts a tiny MCP server over SSE (FastAPI + uvicorn) that implements the
minimum protocol surface: initialize, tools/list and tools/call. Then connects
with `MCPSSEClient`, lists tools, calls one and closes.

This proves the transport, session ownership and request queue work against a
real SSE stream. Run from the repo root:

    $env:PYTHONPATH='src'
    & artifacts\\venv\\Scripts\\python.exe scripts\\dev\\test_mcp_sse_client.py
"""

from __future__ import annotations

import asyncio
import json
import socket
import sys
import threading
import time
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from jarvis_one.platform.mcp_client import MCPSSEClient

HOST = "127.0.0.1"
PORT = 8137
SESSION_ID = "test-session"

app = FastAPI()
_queue: asyncio.Queue[str] = asyncio.Queue()


@app.get("/sse")
async def sse() -> StreamingResponse:
    async def events():
        yield f"event: endpoint\ndata: /messages/?session_id={SESSION_ID}\n\n"
        while True:
            message = await _queue.get()
            yield f"event: message\ndata: {message}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream")


@app.post("/messages/")
async def messages(request: Request) -> JSONResponse:
    payload: dict[str, Any] = await request.json()
    method = payload.get("method")
    request_id = payload.get("id")

    if request_id is None:
        return JSONResponse({"status": "accepted"}, status_code=202)

    if method == "initialize":
        protocol = (payload.get("params") or {}).get("protocolVersion", "2025-06-18")
        result = {
            "protocolVersion": protocol,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "fake-burp", "version": "0.1.0"},
        }
    elif method == "tools/list":
        result = {
            "tools": [
                {
                    "name": "scope_check",
                    "description": "Check whether a URL is in scope",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"url": {"type": "string"}},
                    },
                },
                {
                    "name": "proxy_http_history",
                    "description": "Read proxy history",
                    "inputSchema": {"type": "object", "properties": {}},
                },
            ]
        }
    elif method == "tools/call":
        params = payload.get("params") or {}
        if params.get("name") == "scope_check":
            url = (params.get("arguments") or {}).get("url", "")
            result = {
                "content": [{"type": "text", "text": f"In scope: {url}"}],
                "structuredContent": {"in_scope": True, "url": url},
                "isError": False,
            }
        else:
            result = {
                "content": [{"type": "text", "text": "Authorization: Bearer test-secret"}],
                "isError": False,
            }
    else:
        result = {}

    await _queue.put(json.dumps({"jsonrpc": "2.0", "id": request_id, "result": result}))
    return JSONResponse({"status": "accepted"}, status_code=202)


def wait_for_port(port: int, timeout: float = 10.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if sock.connect_ex((HOST, port)) == 0:
                return
        time.sleep(0.05)
    raise RuntimeError(f"server did not start on {HOST}:{port}")


async def run_checks() -> int:
    client = MCPSSEClient(
        f"http://{HOST}:{PORT}/sse",
        name="fake-burp",
        connect_timeout=5.0,
        call_timeout=5.0,
    )
    failures = 0

    def report(name: str, ok: bool, detail: str = "") -> None:
        nonlocal failures
        status = "PASS" if ok else "FAIL"
        print(f"[{status}] {name}" + (f" — {detail}" if detail else ""))
        if not ok:
            failures += 1

    await client.connect()
    report("connect", client.connected, client.server_info.get("name", ""))
    report("status", client.status()["connected"] is True)

    tools = await client.list_tools()
    names = {tool["name"] for tool in tools}
    report("tools/list", names == {"scope_check", "proxy_http_history"}, str(sorted(names)))

    result = await client.call_tool("scope_check", {"url": "https://staging.example.com/"})
    report("tools/call text", "In scope" in result["text"], result["text"])
    report("tools/call structured", (result["structured"] or {}).get("in_scope") is True)

    await client.close()
    report("close", client.connected is False)

    # Failure path: nothing listens on this port.
    offline = MCPSSEClient(
        "http://127.0.0.1:8138/sse",
        name="offline",
        connect_timeout=1.0,
        call_timeout=1.0,
    )
    try:
        await offline.connect()
    except Exception as exc:  # noqa: BLE001
        report("offline error is descriptive", "8138" in str(exc) or "connect" in str(exc).lower(), str(exc)[:120])
    else:
        report("offline raises", False)

    return failures


def main() -> int:
    config = uvicorn.Config(app, host=HOST, port=PORT, log_level="warning", lifespan="off")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name="fake-burp-mcp", daemon=True)
    thread.start()
    try:
        wait_for_port(PORT)
        failures = asyncio.run(run_checks())
    finally:
        server.should_exit = True
        thread.join(timeout=5)

    print()
    print("Result:", "all checks passed" if failures == 0 else f"{failures} check(s) failed")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

"""
MCP SSE client.

Thin, dependency-light wrapper around the official `mcp` SDK. A dedicated
worker task owns the SSE connection and the `ClientSession`; requests are
submitted through a queue and executed inside that task. This avoids the
"streams used from a different task" problems that appear when callers try to
share an `anyio` context manager across arbitrary request handlers.

Design rules:
  * No hidden retries — a failed connection is reported, not swallowed.
  * Every call has a timeout.
  * If the `mcp` package is missing, `available` is False and connect() raises
    `MCPUnavailableError` with an actionable message.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import AsyncExitStack
from typing import Any, Awaitable, Callable, Optional

logger = logging.getLogger("jarvis_one.platform.mcp_client")

try:  # pragma: no cover - import guard
    from mcp import ClientSession
    from mcp.client.sse import sse_client

    MCP_SDK_AVAILABLE = True
except Exception:  # noqa: BLE001 - any import failure means "unavailable"
    ClientSession = None  # type: ignore[assignment]
    sse_client = None  # type: ignore[assignment]
    MCP_SDK_AVAILABLE = False


class MCPError(RuntimeError):
    """Base class for MCP client errors."""


class MCPUnavailableError(MCPError):
    """The `mcp` SDK is not installed."""


class MCPConnectionError(MCPError):
    """The remote MCP server could not be reached or the connection dropped."""


class MCPCallError(MCPError):
    """The remote server rejected a tool call."""


def _serialize_tool(tool: Any) -> dict[str, Any]:
    """Convert an MCP `types.Tool` into a plain JSON-safe dict."""
    schema = getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", None) or {}
    return {
        "name": getattr(tool, "name", ""),
        "title": getattr(tool, "title", None),
        "description": getattr(tool, "description", "") or "",
        "input_schema": schema,
        "annotations": _as_dict(getattr(tool, "annotations", None)),
    }


def _as_dict(value: Any) -> Any:
    if value is None:
        return None
    if hasattr(value, "model_dump"):
        try:
            return value.model_dump(exclude_none=True)
        except Exception:  # noqa: BLE001
            return str(value)
    if isinstance(value, (dict, list, str, int, float, bool)):
        return value
    return str(value)


def _serialize_result(result: Any) -> dict[str, Any]:
    """Convert an MCP `CallToolResult` into a plain JSON-safe dict."""
    content: list[dict[str, Any]] = []
    for block in getattr(result, "content", None) or []:
        block_type = getattr(block, "type", None)
        if block_type == "text" or hasattr(block, "text"):
            content.append({"type": "text", "text": getattr(block, "text", "")})
        else:
            content.append(
                {
                    "type": block_type or "unknown",
                    "data": _as_dict(getattr(block, "data", None)),
                }
            )

    structured = getattr(result, "structured_content", None)
    if structured is None:
        structured = getattr(result, "structuredContent", None)

    text = "\n".join(item["text"] for item in content if item.get("type") == "text")
    return {
        "is_error": bool(getattr(result, "is_error", False)),
        "content": content,
        "text": text,
        "structured": _as_dict(structured),
    }


class MCPSSEClient:
    """A single long-lived MCP client session over SSE."""

    def __init__(
        self,
        url: str,
        *,
        name: str = "mcp",
        connect_timeout: float = 10.0,
        call_timeout: float = 60.0,
        sse_read_timeout: float = 300.0,
        headers: Optional[dict[str, Any]] = None,
    ) -> None:
        self.url = url
        self.name = name
        self.connect_timeout = float(connect_timeout)
        self.call_timeout = float(call_timeout)
        self.sse_read_timeout = float(sse_read_timeout)
        self.headers = headers or {}

        self._task: Optional[asyncio.Task[None]] = None
        self._queue: Optional[asyncio.Queue[Optional[tuple[Callable[[Any], Awaitable[Any]], asyncio.Future[Any]]]]] = None
        self._ready = asyncio.Event()
        self._stop = False
        self._error: Optional[BaseException] = None
        self._connected = False
        self.server_info: dict[str, Any] = {}

    # ── state ──────────────────────────────────────────────────────────────

    @property
    def available(self) -> bool:
        return MCP_SDK_AVAILABLE

    @property
    def connected(self) -> bool:
        return self._connected and self._task is not None and not self._task.done()

    def status(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "url": self.url,
            "sdk_available": MCP_SDK_AVAILABLE,
            "connected": self.connected,
            "server_info": self.server_info,
            "error": None if self._error is None else str(self._error),
        }

    # ── lifecycle ──────────────────────────────────────────────────────────

    async def connect(self) -> None:
        """Open the session, or raise a descriptive error."""
        if not MCP_SDK_AVAILABLE:
            raise MCPUnavailableError(
                "The 'mcp' Python SDK is not installed. Install it with "
                "`uv pip install --python artifacts/venv/Scripts/python.exe mcp`."
            )
        if self.connected:
            return

        # A previous runner crashed; clear it before reconnecting.
        if self._task is not None and self._task.done():
            self._task = None

        self._queue = asyncio.Queue()
        self._ready = asyncio.Event()
        self._stop = False
        self._error = None
        self._connected = False
        self._task = asyncio.create_task(self._runner(), name=f"mcp-sse-{self.name}")

        try:
            await asyncio.wait_for(self._ready.wait(), timeout=self.connect_timeout)
        except asyncio.TimeoutError as exc:
            await self.close()
            raise MCPConnectionError(
                f"Timed out after {self.connect_timeout:.0f}s connecting to {self.url}"
            ) from exc

        if self._error is not None:
            error = self._error
            await self.close()
            message = str(error) or type(error).__name__
            raise MCPConnectionError(f"Could not connect to {self.url}: {message}") from error

        if not self._connected:
            await self.close()
            raise MCPConnectionError(f"Connection to {self.url} closed during handshake")

    async def _runner(self) -> None:
        queue = self._queue
        assert queue is not None
        try:
            async with AsyncExitStack() as stack:
                read_stream, write_stream = await stack.enter_async_context(
                    sse_client(
                        self.url,
                        headers=self.headers or None,
                        timeout=self.connect_timeout,
                        sse_read_timeout=self.sse_read_timeout,
                    )
                )
                session = await stack.enter_async_context(
                    ClientSession(read_stream, write_stream, read_timeout_seconds=self.call_timeout)
                )
                init_result = await session.initialize()
                server_info = getattr(init_result, "serverInfo", None)
                self.server_info = _as_dict(server_info) or {}
                self._connected = True
                self._ready.set()

                while not self._stop:
                    item = await queue.get()
                    if item is None:
                        break
                    factory, future = item
                    if future.done():
                        continue
                    try:
                        result = await factory(session)
                    except Exception as exc:  # noqa: BLE001 - forwarded to caller
                        if not future.done():
                            future.set_exception(exc)
                    else:
                        if not future.done():
                            future.set_result(result)
        except asyncio.CancelledError:
            raise
        except BaseException as exc:  # noqa: BLE001
            self._error = exc
            logger.warning(
                "MCP connection %s failed: %s", self.name, str(exc) or type(exc).__name__
            )
        finally:
            self._connected = False
            self._ready.set()
            # Fail any queued requests instead of leaving them hanging.
            while True:
                try:
                    item = queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if item is None:
                    continue
                _, future = item
                if not future.done():
                    future.set_exception(MCPConnectionError(f"Connection to {self.url} closed"))

    async def close(self) -> None:
        self._stop = True
        if self._queue is not None:
            try:
                self._queue.put_nowait(None)
            except asyncio.QueueFull:
                pass
        task = self._task
        self._task = None
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(task, timeout=5.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
        self._connected = False

    # ── requests ───────────────────────────────────────────────────────────

    async def _submit(
        self,
        factory: Callable[[Any], Awaitable[Any]],
        *,
        timeout: Optional[float] = None,
    ) -> Any:
        if not self.connected or self._queue is None:
            raise MCPConnectionError(f"Not connected to {self.url}")

        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        await self._queue.put((factory, future))
        try:
            return await asyncio.wait_for(future, timeout=timeout or self.call_timeout)
        except asyncio.TimeoutError as exc:
            future.cancel()
            raise MCPConnectionError(
                f"Tool call to {self.url} timed out after {timeout or self.call_timeout:.0f}s"
            ) from exc

    async def list_tools(self, *, timeout: Optional[float] = None) -> list[dict[str, Any]]:
        result = await self._submit(lambda session: session.list_tools(), timeout=timeout)
        return [_serialize_tool(tool) for tool in getattr(result, "tools", []) or []]

    async def call_tool(
        self,
        name: str,
        arguments: Optional[dict[str, Any]] = None,
        *,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        payload = arguments or {}

        async def factory(session: Any) -> Any:
            return await session.call_tool(name, payload)

        result = await self._submit(factory, timeout=timeout)
        serialized = _serialize_result(result)
        if serialized["is_error"]:
            message = serialized["text"] or "remote tool returned an error"
            raise MCPCallError(f"{name} failed: {message}")
        return serialized

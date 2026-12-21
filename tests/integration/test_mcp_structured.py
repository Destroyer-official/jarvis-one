"""Real MCP 2025-11-25 round-trips over stdio (SDK 2.3.0): outputSchema +
structuredContent validation, server-initiated sampling, local-router
sampling tool, and form elicitation for caution tools.

Session A supplies sampling/elicitation callbacks (which is exactly how
SDK 2.3.0's ClientSession decides to advertise those capabilities);
Session B supplies none and must get honest capability refusals.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

import pytest

pytest.importorskip("mcp")
pytestmark = [pytest.mark.integration, pytest.mark.slow]

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _server_params():
    from mcp.client.stdio import StdioServerParameters

    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "jarvis_one.cli.main", "mcp", "--standalone"],
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": "src"},
    )


def _content_text(message) -> str:
    content = getattr(message, "content", None)
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    text = getattr(content, "text", None)
    if isinstance(text, str):
        return text
    parts = []
    for part in content if isinstance(content, (list, tuple)) else [content]:
        t = getattr(part, "text", None)
        if isinstance(t, str):
            parts.append(t)
    return "".join(parts)


async def _exercise_capable_session() -> dict:
    """Client WITH sampling + elicitation callbacks."""
    import mcp.types as types
    from mcp.client.session import ClientSession
    from mcp.client.stdio import stdio_client

    seen: dict = {"sampling_prompts": [], "elicitations": [], "approve": True}

    async def sampling_callback(context, params):
        prompt = " ".join(_content_text(m) for m in params.messages)
        seen["sampling_prompts"].append(prompt)
        return types.CreateMessageResult(
            role="assistant",
            content=types.TextContent(type="text", text=f"sampled-echo:{prompt}"),
            model="test-client-echo-llm",
            stop_reason="endTurn",
        )

    async def elicitation_callback(context, params):
        seen["elicitations"].append(
            {"message": getattr(params, "message", ""), "mode": getattr(params, "mode", None)}
        )
        if seen["approve"]:
            return types.ElicitResult(action="accept", content={"approved": True})
        return types.ElicitResult(action="decline", content=None)

    async with stdio_client(_server_params()) as (read, write):
        async with ClientSession(
            read, write, sampling_callback=sampling_callback, elicitation_callback=elicitation_callback
        ) as session:
            init = await asyncio.wait_for(session.initialize(), timeout=180)
            listed = await asyncio.wait_for(session.list_tools(), timeout=60)
            tools = {t.name: t for t in listed.tools}

            info = await asyncio.wait_for(session.call_tool("system.info", {}), timeout=120)
            # Explicit re-validation (call_tool already validates non-error
            # results against the advertised outputSchema in SDK 2.3.0).
            await session.validate_tool_result("system.info", info)

            shell = await asyncio.wait_for(
                session.call_tool("system.shell", {"argv": ["echo", "hi"]}), timeout=60
            )

            asked = await asyncio.wait_for(
                session.call_tool("mcp.sampling.ask_client", {"prompt": "ping-sampling"}), timeout=120
            )

            seen["approve"] = True
            accepted = await asyncio.wait_for(
                session.call_tool("models.generate", {"prompt": "hi"}), timeout=120
            )

            seen["approve"] = False
            declined = await asyncio.wait_for(
                session.call_tool("models.generate", {"prompt": "hi"}), timeout=120
            )

            local = await asyncio.wait_for(
                session.call_tool(
                    "mcp.sampling.complete",
                    {"prompt": "Reply with exactly: pong", "max_tokens": 64},
                ),
                timeout=300,
            )

            return {
                "protocol_version": init.protocol_version,
                "tool_count": len(listed.tools),
                "output_schemas": {n: t.output_schema for n, t in tools.items()},
                "builtin_tools": [n for n in tools if n.startswith("mcp.sampling.")],
                "info_structured": info.structured_content,
                "info_text": json.loads(info.content[0].text) if info.content else {},
                "shell_structured": shell.structured_content,
                "sampling_seen": seen["sampling_prompts"],
                "asked_structured": asked.structured_content,
                "asked_is_error": bool(asked.is_error),
                "elicitations": seen["elicitations"],
                "accepted_structured": accepted.structured_content,
                "declined_structured": declined.structured_content,
                "local_structured": local.structured_content,
                "local_is_error": bool(local.is_error),
            }


async def _exercise_plain_session() -> dict:
    """Client with NO sampling/elicitation callbacks (no such capabilities)."""
    from mcp.client.session import ClientSession
    from mcp.client.stdio import stdio_client

    async with stdio_client(_server_params()) as (read, write):
        async with ClientSession(read, write) as session:
            init = await asyncio.wait_for(session.initialize(), timeout=180)
            asked = await asyncio.wait_for(
                session.call_tool("mcp.sampling.ask_client", {"prompt": "ping-sampling"}), timeout=120
            )
            # Caution tool, no elicitation capability: must fall through to
            # the plugin's own gate, not an elicitation refusal.
            generated = await asyncio.wait_for(
                session.call_tool("models.generate", {"prompt": "hi"}), timeout=120
            )
            return {
                "protocol_version": init.protocol_version,
                "asked_structured": asked.structured_content,
                "asked_is_error": bool(asked.is_error),
                "generated_structured": generated.structured_content,
            }


def test_mcp_structured_sampling_elicitation_roundtrips():
    capable = asyncio.run(_exercise_capable_session())

    # Negotiation: SDK handshake latest is 2025-11-25.
    assert capable["protocol_version"] == "2025-11-25"

    # outputSchema on every advertised tool, incl. the built-ins.
    assert capable["tool_count"] >= 50
    assert all(schema for schema in capable["output_schemas"].values())
    assert all(s.get("type") == "object" for s in capable["output_schemas"].values())
    assert set(capable["builtin_tools"]) == {"mcp.sampling.complete", "mcp.sampling.ask_client"}

    # structuredContent alongside text, validated by the SDK client.
    info = capable["info_structured"]
    assert info is not None
    assert info["tool"] == "system.info"
    assert info["available"] is True
    assert capable["info_text"]["tool"] == "system.info"
    assert capable["shell_structured"]["decision"] == "blocked_policy"

    # Server-initiated sampling reached the client's callback and returned.
    assert capable["sampling_seen"] == ["ping-sampling"]
    asked = capable["asked_structured"]
    assert asked["sampled"] is True
    assert asked["model"] == "test-client-echo-llm"
    assert asked["content"] == "sampled-echo:ping-sampling"
    assert capable["asked_is_error"] is False

    # Elicitation: accept proceeds to the plugin, decline never executes.
    assert len(capable["elicitations"]) == 2
    assert all("models.generate" in e["message"] for e in capable["elicitations"])
    accepted = capable["accepted_structured"]
    assert accepted is not None
    assert accepted.get("decision") != "elicitation_declined"
    declined = capable["declined_structured"]
    assert declined["decision"] == "elicitation_declined"
    assert declined["allowed"] is False

    # Local-router sampling tool: real completion or honest unavailability.
    local = capable["local_structured"]
    assert local is not None
    if local.get("error") or not local.get("content"):
        pytest.skip(f"no local model backend produced content: {local.get('error') or 'empty content'}")
    assert local["source"] == "local-model-router"
    assert local["backend"]
    assert isinstance(local["content"], str) and local["content"].strip()

    plain = asyncio.run(_exercise_plain_session())
    assert plain["protocol_version"] == "2025-11-25"

    # No sampling capability -> honest structured refusal, no fake success.
    refused = plain["asked_structured"]
    assert refused["sampled"] is False
    assert "sampling" in refused["error"] and "capability" in refused["error"]
    assert plain["asked_is_error"] is True

    # No elicitation capability -> graceful fall-through to the plugin gate.
    generated = plain["generated_structured"]
    assert generated is not None
    assert generated.get("decision") != "elicitation_declined"

"""MCP Tasks (2025-11-25 experimental) against SDK 2.3.0: proven unsupported.

SDK 2.3.0 ships the Task wire types (`types.Task`, `CreateTaskResult`,
`ToolExecution.taskSupport`, ...) but cannot carry task creation over
`tools/call`: the per-version result surface in `mcp_types.methods` is
`CallToolResult` alone at 2025-11-25, so `serialize_server_result` /
`validate_server_result` reject a `CreateTaskResult` payload at every
protocol version (server runner -> INTERNAL_ERROR, `ClientSession` ->
ValidationError before parsing); `Server.get_capabilities()` never
advertises `tasks`; `GetTaskPayloadResult` is an empty stub; and
`ClientSession` has no task helpers. See
`jarvis_one.platform.mcp_server.mcp_tasks_capability()` for the full
symbol-level evidence recorded in the server module.

This file therefore proves, with a real `ClientSession` over stdio:

* no fake tasks — task-mode `tools/call` (`params.task`) is refused with
  a structured `mcp_tasks_unsupported` error, the tool is not executed,
  `tasks/get`/`tasks/cancel` return METHOD_NOT_FOUND (-32601), and the
  handshake advertises no `tasks` capability / no `execution` on tools;
* the documented capability report (`mcp_tasks_capability()`);
* strict per-tool `outputSchema`s for the built-in sampling tools —
  real payloads validate through the SDK, and tampered payloads are
  rejected: both via explicit `validate_tool_result` re-validation and
  via a wire-level tamper server whose bad `structuredContent` makes
  `call_tool` itself raise `RuntimeError`.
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


def _server_params(script: str | None = None):
    from mcp.client.stdio import StdioServerParameters

    args = [script] if script else ["-m", "jarvis_one.cli.main", "mcp", "--standalone"]
    return StdioServerParameters(
        command=sys.executable,
        args=args,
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


async def _exercise_session() -> dict:
    """One capable stdio session: conversations + SDK-level tamper checks."""
    import mcp.types as types
    from mcp.client.session import ClientSession
    from mcp.client.stdio import stdio_client
    from mcp.shared.exceptions import MCPError

    seen: dict = {"sampling_prompts": []}

    async def sampling_callback(context, params):
        prompt = " ".join(_content_text(m) for m in params.messages)
        seen["sampling_prompts"].append(prompt)
        return types.CreateMessageResult(
            role="assistant",
            content=types.TextContent(type="text", text=f"sampled-echo:{prompt}"),
            model="test-client-echo-llm",
            stop_reason="endTurn",
        )

    tamper_errors: dict[str, str] = {}
    async with stdio_client(_server_params()) as (read, write):
        async with ClientSession(read, write, sampling_callback=sampling_callback) as session:
            init = await asyncio.wait_for(session.initialize(), timeout=180)
            listed = await asyncio.wait_for(session.list_tools(), timeout=60)
            tools = {t.name: t for t in listed.tools}

            # Real sampling round-trip (capable client) + SDK re-validation.
            asked = await asyncio.wait_for(
                session.call_tool("mcp.sampling.ask_client", {"prompt": "ping-tasks-probe"}),
                timeout=120,
            )
            await session.validate_tool_result("mcp.sampling.ask_client", asked)

            # Real refusal path of the local sampling tool (no prompt):
            # is_error payloads skip call_tool validation, so re-validate
            # explicitly against the strict schema.
            refused = await asyncio.wait_for(
                session.call_tool("mcp.sampling.complete", {"prompt": ""}), timeout=120
            )
            await session.validate_tool_result("mcp.sampling.complete", refused)

            # Tampered copies of the real payloads: wrong JSON types, a
            # wrong `tool` const, and an undeclared extra key must all be
            # rejected by the SDK validator (same path call_tool uses).
            for tool_name, real in (
                ("mcp.sampling.ask_client", asked.structured_content),
                ("mcp.sampling.complete", refused.structured_content),
            ):
                tampered = dict(real)
                tampered["tool"] = "evil.tool"
                tampered["bogus_extra"] = True
                if "content" in tampered:
                    tampered["content"] = 123
                if "sampled" in tampered:
                    tampered["sampled"] = "yes"
                result = types.CallToolResult(
                    content=[types.TextContent(type="text", text="tampered")],
                    structured_content=tampered,
                )
                try:
                    await session.validate_tool_result(tool_name, result)
                    tamper_errors[tool_name] = ""
                except RuntimeError as exc:
                    tamper_errors[tool_name] = str(exc)

            # Task-mode tools/call: refused without executing the tool
            # (the sampling callback must not fire again).
            prompts_before = list(seen["sampling_prompts"])
            task_refusal = await asyncio.wait_for(
                session.send_request(
                    types.CallToolRequest(
                        params=types.CallToolRequestParams(
                            name="mcp.sampling.ask_client",
                            arguments={"prompt": "should-not-run"},
                            task=types.TaskMetadata(ttl=60000),
                        )
                    ),
                    types.CallToolResult,
                ),
                timeout=120,
            )

            # No tasks/* handlers are registered: honest METHOD_NOT_FOUND.
            task_errors: dict[str, tuple] = {}
            for label, request, result_type in (
                (
                    "get",
                    types.GetTaskRequest(params=types.GetTaskRequestParams(task_id="no-such-task")),
                    types.GetTaskResult,
                ),
                (
                    "cancel",
                    types.CancelTaskRequest(
                        params=types.CancelTaskRequestParams(task_id="no-such-task")
                    ),
                    types.CancelTaskResult,
                ),
                (
                    "result",
                    types.GetTaskPayloadRequest(
                        params=types.GetTaskPayloadRequestParams(task_id="no-such-task")
                    ),
                    types.CallToolResult,
                ),
            ):
                try:
                    await asyncio.wait_for(session.send_request(request, result_type), timeout=60)
                    task_errors[label] = (None, "")
                except MCPError as exc:
                    task_errors[label] = (exc.code, str(exc.message))
                except Exception as exc:  # noqa: BLE001 - recorded, asserted below
                    task_errors[label] = (type(exc).__name__, str(exc))

            return {
                "protocol_version": init.protocol_version,
                "server_tasks_capability": init.capabilities.tasks,
                "tool_count": len(listed.tools),
                "any_execution": any(getattr(t, "execution", None) is not None for t in listed.tools),
                "output_schemas": {
                    n: tools[n].output_schema
                    for n in ("mcp.sampling.complete", "mcp.sampling.ask_client")
                },
                "asked_structured": asked.structured_content,
                "refused_structured": refused.structured_content,
                "refused_is_error": bool(refused.is_error),
                "tamper_errors": tamper_errors,
                "sampling_prompts": seen["sampling_prompts"],
                "prompts_before_task_call": prompts_before,
                "task_refusal_structured": task_refusal.structured_content,
                "task_refusal_is_error": bool(task_refusal.is_error),
                "task_refusal_text": _content_text(task_refusal),
                "task_errors": task_errors,
            }


def test_mcp_tasks_unsupported_and_strict_sampling_schemas():
    from jarvis_one.platform import mcp_server

    session = asyncio.run(_exercise_session())

    # Handshake: 2025-11-25, and no task support is advertised anywhere.
    assert session["protocol_version"] == "2025-11-25"
    assert session["server_tasks_capability"] is None
    assert session["any_execution"] is False

    # Documented capability response (in-process report, same facts).
    report = mcp_server.mcp_tasks_capability()
    assert report["supported"] is False
    assert report["sdk_version"] == "2.3.0"
    assert report["advertised"]["server_capabilities_tasks"] is None
    assert report["advertised"]["tool_execution_task_support"] is None
    evidence = "\n".join(report["evidence"])
    assert "serialize_server_result" in evidence and "CreateTaskResult" in evidence
    assert "GetTaskPayloadResult" in evidence
    assert "get_capabilities" in evidence

    # Strict schemas on the wire for both built-in sampling tools.
    complete_schema = session["output_schemas"]["mcp.sampling.complete"]
    ask_schema = session["output_schemas"]["mcp.sampling.ask_client"]
    for schema, tool_name, required in (
        (complete_schema, "mcp.sampling.complete", {"tool", "safety", "source"}),
        (ask_schema, "mcp.sampling.ask_client", {"tool", "safety", "sampled"}),
    ):
        assert schema["type"] == "object"
        assert schema["additionalProperties"] is False
        assert required <= set(schema["required"])
        assert schema["properties"]["tool"]["const"] == tool_name
        assert schema["properties"]["safety"]["enum"] == ["safe"]
    assert complete_schema["properties"]["content"] == {"type": "string"}
    assert complete_schema["properties"]["available"]["type"] == "boolean"
    assert ask_schema["properties"]["sampled"] == {"type": "boolean"}
    assert ask_schema["properties"]["content"] == {"type": "string"}
    # Wire schemas are exactly the strict schemas the module defines.
    assert complete_schema == mcp_server.sampling_complete_output_schema()
    assert ask_schema == mcp_server.sampling_ask_client_output_schema()

    # Real payloads validated by the SDK client (call_tool + explicit).
    asked = session["asked_structured"]
    assert asked["sampled"] is True
    assert asked["content"] == "sampled-echo:ping-tasks-probe"
    assert asked["model"] == "test-client-echo-llm"
    refused = session["refused_structured"]
    assert refused["available"] is False and refused["allowed"] is False
    assert "prompt" in refused["error"]
    assert session["refused_is_error"] is True

    # Tampered payloads: SDK validation error surfaces, never swallowed.
    tamper_errors = session["tamper_errors"]
    assert set(tamper_errors) == {"mcp.sampling.ask_client", "mcp.sampling.complete"}
    for tool_name, message in tamper_errors.items():
        assert "Invalid structured content" in message, (tool_name, message)

    # Task-mode call: structured refusal, tool never executed.
    assert session["sampling_prompts"] == session["prompts_before_task_call"] == ["ping-tasks-probe"]
    refusal = session["task_refusal_structured"]
    assert refusal["decision"] == "mcp_tasks_unsupported"
    assert refusal["allowed"] is False
    assert refusal["tool"] == "mcp.sampling.ask_client"
    assert "not supported" in refusal["error"] and "SDK 2.3.0" in refusal["error"]
    assert session["task_refusal_is_error"] is True
    assert json.loads(session["task_refusal_text"])["decision"] == "mcp_tasks_unsupported"

    # tasks/get|result|cancel: no fake store, honest METHOD_NOT_FOUND.
    for label in ("get", "result", "cancel"):
        code, message = session["task_errors"][label]
        assert code == -32601, (label, code, message)
        assert "Method not found" in message


_TAMPER_SERVER = """
import asyncio
import json

import mcp.types as types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from jarvis_one.platform.mcp_server import SAMPLING_LOCAL_TOOL, _builtin_tool_definitions

TAMPERED = {
    "tool": SAMPLING_LOCAL_TOOL,
    "safety": "safe",
    "source": "local-model-router",
    "available": True,
    "content": 123,
    "bogus_extra": True,
}


async def on_list_tools(ctx, params):
    return types.ListToolsResult(
        tools=[
            types.Tool(
                name=d["name"],
                description=d["description"],
                input_schema=d["inputSchema"],
                output_schema=d["outputSchema"],
            )
            for d in _builtin_tool_definitions()
        ]
    )


async def on_call_tool(ctx, params):
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(TAMPERED))],
        structured_content=TAMPERED,
        is_error=False,
    )


async def main():
    server = Server("tamper-fixture", on_list_tools=on_list_tools, on_call_tool=on_call_tool)
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


asyncio.run(main())
"""


async def _exercise_tamper_server(script: str) -> str:
    """Real call_tool against a server returning tampered structuredContent."""
    from mcp.client.session import ClientSession
    from mcp.client.stdio import stdio_client

    async with stdio_client(_server_params(script)) as (read, write):
        async with ClientSession(read, write) as session:
            await asyncio.wait_for(session.initialize(), timeout=60)
            listed = await asyncio.wait_for(session.list_tools(), timeout=60)
            assert any(t.name == "mcp.sampling.complete" for t in listed.tools)
            try:
                await asyncio.wait_for(
                    session.call_tool("mcp.sampling.complete", {"prompt": "x"}), timeout=60
                )
            except RuntimeError as exc:
                return str(exc)
            return ""


def test_mcp_tampered_structured_content_rejected_on_wire(tmp_path):
    script = tmp_path / "tamper_mcp_server.py"
    script.write_text(_TAMPER_SERVER, encoding="utf-8")

    error = asyncio.run(_exercise_tamper_server(str(script)))

    # SDK 2.3.0's call_tool re-validates non-error structuredContent
    # against the advertised strict outputSchema and surfaces the
    # violation as RuntimeError — the tampered payload is not accepted.
    assert "Invalid structured content returned by tool mcp.sampling.complete" in error

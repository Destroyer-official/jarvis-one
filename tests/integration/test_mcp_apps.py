"""MCP Apps (SEP-1865 / SEP-2133 `io.modelcontextprotocol/ui`) on SDK 2.3.0.

SDK 2.3.0 *does* support MCP Apps — verified symbol-by-symbol against
the installed package (full evidence in
`jarvis_one.platform.mcp_server.mcp_apps_capability()`):

* `mcp.server.apps` ships `EXTENSION_ID`/`APP_MIME_TYPE`
  (`text/html;profile=mcp-app`), `Apps.tool()` stamping
  `_meta.ui.resourceUri`, `add_html_resource()`/`add_resource()`
  requiring `ui://` + that exact MIME type, and
  `client_supports_apps()` checking the client's advertised
  `mimeTypes`.
* The low-level `Server` used here accepts `on_list_resources` /
  `on_list_resource_templates` / `on_read_resource` (core
  `resources/list|templates/list|read`) and advertises a
  `ResourcesCapability`; `types.Tool._meta`, `types.Resource` and
  `types.TextResourceContents` carry the UI meta/MIME type.
* Per-version sieve (verified by execution): at 2025-11-25 the
  `tools/list` `_meta.ui`, `resources/list` MIME/`_meta.ui` and
  `resources/read` contents survive, but `ServerCapabilities.extensions`
  is dropped (v2025 capabilities model has no `extensions` field);
  at 2026-07-28 it is retained.

This file proves, with a real `ClientSession` over stdio against the
real server (plus in-process live-at-read checks):

* `list_resources` returns exactly `ui://jarvis/dashboard` served as
  `text/html;profile=mcp-app` with the `_meta.ui.csp` meta;
* `read_resource` returns self-contained HTML (no scripts, no
  external URLs) whose plugin/tool counts match the live
  `list_tools` enumeration, regenerated per read;
* the `mcp.dashboard` tool definition carries
  `_meta.ui.resourceUri` pointing at that resource, and calling it
  returns the same live counts as schema-validated structuredContent;
* unknown resource URIs fail honestly with INVALID_PARAMS (-32602),
  and `resources/templates/list` is an honest empty list.
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
from datetime import datetime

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


def _html_fields(text: str) -> dict[str, int]:
    return {name: int(value) for name, value in re.findall(r'data-field="(\w+)">(\d+)<', text)}


def _generated_at(text: str) -> str:
    match = re.search(r'datetime="([^"]+)"', text)
    return match.group(1) if match else ""


async def _exercise_session() -> dict:
    """One Apps-capable stdio session: tools + resources + dashboard tool."""
    from mcp.client.session import ClientSession
    from mcp.client.stdio import stdio_client
    from mcp.shared.exceptions import MCPError

    async with stdio_client(_server_params()) as (read, write):
        async with ClientSession(
            read,
            write,
            extensions={
                "io.modelcontextprotocol/ui": {"mimeTypes": ["text/html;profile=mcp-app"]}
            },
        ) as session:
            init = await asyncio.wait_for(session.initialize(), timeout=180)
            listed = await asyncio.wait_for(session.list_tools(), timeout=60)
            tools = {t.name: t for t in listed.tools}
            dashboard_tool = tools.get("mcp.dashboard")

            listed_resources = await asyncio.wait_for(session.list_resources(), timeout=60)
            templates = await asyncio.wait_for(session.list_resource_templates(), timeout=60)

            first_read = await asyncio.wait_for(
                session.read_resource("ui://jarvis/dashboard"), timeout=60
            )
            second_read = await asyncio.wait_for(
                session.read_resource("ui://jarvis/dashboard"), timeout=60
            )

            bad_uri_error: tuple = (None, "")
            try:
                await asyncio.wait_for(session.read_resource("ui://jarvis/nope"), timeout=60)
            except MCPError as exc:
                bad_uri_error = (exc.code, str(exc.message))
            except Exception as exc:  # noqa: BLE001 - recorded, asserted below
                bad_uri_error = (type(exc).__name__, str(exc))

            called = await asyncio.wait_for(session.call_tool("mcp.dashboard", {}), timeout=60)
            # call_tool already schema-validates non-error results in
            # SDK 2.3.0; re-validate explicitly for the record.
            await session.validate_tool_result("mcp.dashboard", called)

            caps_resources = init.capabilities.resources
            return {
                "protocol_version": init.protocol_version,
                "resources_capability": (
                    None
                    if caps_resources is None
                    else {
                        "subscribe": caps_resources.subscribe,
                        "list_changed": caps_resources.list_changed,
                    }
                ),
                # At negotiated 2025-11-25 the per-version sieve drops
                # ServerCapabilities.extensions (see module docstring).
                "server_extensions": init.capabilities.extensions,
                "tool_count": len(listed.tools),
                "dashboard_meta": dashboard_tool.meta if dashboard_tool else None,
                "dashboard_output_schema": (
                    dashboard_tool.output_schema if dashboard_tool else None
                ),
                "resources": [
                    {
                        "name": r.name,
                        "title": r.title,
                        "uri": r.uri,
                        "mime_type": r.mime_type,
                        "meta": r.meta,
                    }
                    for r in listed_resources.resources
                ],
                "templates": templates.resource_templates,
                "first_content": (
                    {
                        "uri": first_read.contents[0].uri,
                        "mime_type": first_read.contents[0].mime_type,
                        "text": first_read.contents[0].text,
                    }
                    if first_read.contents
                    else None
                ),
                "second_text": second_read.contents[0].text if second_read.contents else "",
                "bad_uri_error": bad_uri_error,
                "called_structured": called.structured_content,
                "called_is_error": bool(called.is_error),
            }


def test_mcp_apps_dashboard_roundtrip():
    from jarvis_one.platform import mcp_server

    # SDK constants this server mirrors are the installed SDK's own.
    from mcp.server.apps import APP_MIME_TYPE, EXTENSION_ID, Apps

    assert mcp_server.MCP_APP_MIME_TYPE == APP_MIME_TYPE == "text/html;profile=mcp-app"
    assert mcp_server.MCP_APPS_EXTENSION_ID == EXTENSION_ID == "io.modelcontextprotocol/ui"
    assert mcp_server.DASHBOARD_RESOURCE_URI == "ui://jarvis/dashboard"
    # The SDK's own validation rejects non-ui:// app URIs.
    with pytest.raises(ValueError, match="ui://"):
        Apps().add_html_resource("http://example.invalid/app.html", "<html></html>")

    # Documented capability report (in-process, same facts as the wire).
    report = mcp_server.mcp_apps_capability()
    assert report["supported"] is True
    assert report["sdk_version"] == "2.3.0"
    assert report["sdk_constants_match"] is True
    assert report["extension_id"] == "io.modelcontextprotocol/ui"
    assert report["mime_type"] == "text/html;profile=mcp-app"
    assert report["advertised"]["tool_meta_ui"] == {
        "resourceUri": "ui://jarvis/dashboard",
        "visibility": ["model", "app"],
    }
    evidence = "\n".join(report["evidence"])
    assert "serialize_server_result" in evidence
    assert "client_supports_apps" in evidence
    assert "2025-11-25" in evidence and "2026-07-28" in evidence

    session = asyncio.run(_exercise_session())

    # Negotiation: 2025-11-25; resources capability advertised
    # (subscribe/listChanged honestly False), extensions sieved away
    # at this version (retained pre-sieve — asserted in-process below).
    assert session["protocol_version"] == "2025-11-25"
    assert session["resources_capability"] == {"subscribe": False, "list_changed": False}
    assert session["server_extensions"] is None

    # Tool definition carries the MCP Apps meta pointing at the resource.
    assert session["dashboard_meta"] == {
        "ui": {"resourceUri": "ui://jarvis/dashboard", "visibility": ["model", "app"]}
    }
    schema = session["dashboard_output_schema"]
    assert schema["additionalProperties"] is False
    assert schema["properties"]["tool"]["const"] == "mcp.dashboard"
    assert schema["properties"]["resource_uri"]["const"] == "ui://jarvis/dashboard"
    assert {"tool", "safety", "source", "resource_uri"} <= set(schema["required"])
    assert schema == mcp_server.dashboard_output_schema()

    # resources/list: exactly the one ui:// dashboard resource.
    assert session["templates"] == []
    (resource,) = session["resources"]
    assert resource["uri"] == "ui://jarvis/dashboard"
    assert resource["name"] == "jarvis-dashboard"
    assert resource["mime_type"] == "text/html;profile=mcp-app"
    assert resource["meta"] == mcp_server.dashboard_resource_meta()

    # resources/read: self-contained HTML with live counts that match
    # the tools/list enumeration and the dashboard tool payload.
    first = session["first_content"]
    assert first["uri"] == "ui://jarvis/dashboard"
    assert first["mime_type"] == "text/html;profile=mcp-app"
    html_text = first["text"]
    assert html_text.startswith("<!DOCTYPE html>")
    assert "<title>JARVIS ONE Dashboard</title>" in html_text
    assert 'data-resource-uri="ui://jarvis/dashboard"' in html_text
    assert "<script" not in html_text.lower()
    assert "http://" not in html_text and "https://" not in html_text

    fields = _html_fields(html_text)
    assert fields["tool_count"] == session["tool_count"]
    assert fields["plugin_tool_count"] + fields["builtin_tool_count"] == fields["tool_count"]
    assert fields["builtin_tool_count"] == 3  # sampling x2 + dashboard
    assert fields["plugin_count"] >= 1

    # Each response is timestamped; wall-clock resolution may make
    # consecutive reads share the same timestamp.
    second_fields = _html_fields(session["second_text"])
    assert second_fields == fields
    for generated_at in (_generated_at(html_text), _generated_at(session["second_text"])):
        timestamp = datetime.fromisoformat(generated_at)
        assert timestamp.utcoffset() is not None

    # Unknown URIs are honest INVALID_PARAMS errors, not empty pages.
    code, message = session["bad_uri_error"]
    assert code == -32602
    assert "ui://jarvis/nope" in message

    # The paired tool returns the same live counts (schema-validated
    # by the SDK client during call_tool + validate_tool_result).
    called = session["called_structured"]
    assert session["called_is_error"] is False
    assert called["tool"] == "mcp.dashboard"
    assert called["safety"] == "safe"
    assert called["source"] == "live-registry"
    assert called["resource_uri"] == "ui://jarvis/dashboard"
    assert called["plugin_count"] == fields["plugin_count"]
    assert called["plugin_tool_count"] == fields["plugin_tool_count"]
    assert called["builtin_tool_count"] == fields["builtin_tool_count"] == 3
    assert called["tool_count"] == fields["tool_count"] == session["tool_count"]
    assert len(called["plugins"]) == called["plugin_count"]
    assert sum(row["tool_count"] for row in called["plugins"]) == called["plugin_tool_count"]


class _FakePlugin:
    def __init__(self, name, specs):
        self._name = name
        self._specs = specs

    @property
    def name(self):
        return self._name

    def tools(self):
        return list(self._specs)


def _fake_registry():
    from jarvis_one.platform.plugin import ToolSpec

    async def handler():
        return {}

    specs = [
        ToolSpec("system.info", "Info", handler, safety="safe", category="system"),
        ToolSpec("things.echo", "Echo", handler, safety="caution", category="things"),
    ]
    return SimpleNamespaceRegistry(
        {
            "system_os": _FakePlugin("system_os", specs[:1]),
            "things": _FakePlugin("things", specs[1:]),
        },
        specs,
        handler,
    )


class SimpleNamespaceRegistry:
    """Minimal registry double: plugins map + one extra spec factory."""

    def __init__(self, plugins, specs, handler):
        self.plugins = plugins
        self._specs = specs
        self._handler = handler

    async def ensure_tool(self, name):
        return next((s for s in self._specs if s.name == name), None)

    async def run_tool(self, name, **kwargs):
        return {}


def test_mcp_apps_dashboard_html_is_live_at_read_time():
    """Counts come from the registry at read time, never captured HTML."""
    from jarvis_one.platform import mcp_server
    from jarvis_one.platform.plugin import ToolSpec

    registry = _fake_registry()
    before = mcp_server.dashboard_status(registry)
    assert (before["plugin_count"], before["plugin_tool_count"], before["tool_count"]) == (2, 2, 5)
    html_before = mcp_server.dashboard_html(registry)
    assert 'data-field="plugin_count">2<' in html_before
    assert "extra_plugin" not in html_before

    # Mutate the live registry after server/html generation inputs existed:
    # the next read must reflect it (no static snapshot anywhere).
    registry.plugins["extra_plugin"] = _FakePlugin(
        "extra_plugin",
        [ToolSpec("extra.one", "One", registry._handler, safety="safe", category="extra")],
    )
    after = mcp_server.dashboard_status(registry)
    assert (after["plugin_count"], after["plugin_tool_count"], after["tool_count"]) == (3, 3, 6)
    html_after = mcp_server.dashboard_html(registry)
    assert 'data-field="plugin_count">3<' in html_after
    assert 'data-field="tool_count">6<' in html_after
    assert "extra_plugin" in html_after

    # Server wiring (pre-sieve): resources handlers registered, Apps
    # extension advertised under Server.extensions, resources capability on.
    server = mcp_server.build_server(registry)
    assert "resources/list" in server._request_handlers
    assert "resources/templates/list" in server._request_handlers
    assert "resources/read" in server._request_handlers
    assert "resources/subscribe" not in server._request_handlers
    assert server.extensions == {"io.modelcontextprotocol/ui": {}}
    caps = server.get_capabilities()
    assert caps.resources is not None
    assert caps.resources.subscribe is False
    assert caps.extensions == {"io.modelcontextprotocol/ui": {}}

    # The built-in definition carries the UI meta before wire sieving.
    definitions = {d["name"]: d for d in mcp_server._builtin_tool_definitions()}
    assert definitions["mcp.dashboard"]["meta"] == {
        "ui": {"resourceUri": "ui://jarvis/dashboard", "visibility": ["model", "app"]}
    }

"""
JARVIS ONE MCP server.

Exposes every plugin tool in the kernel registry over the Model Context
Protocol (stdio by default, streamable HTTP with `--transport http`):

    jarvis mcp                       # stdio (for local MCP clients)
    jarvis-mcp --transport http --port 8766

Tool definitions come from each plugin's declared `ToolSpec`s without
setting plugins up; calling a tool lazily sets up only its owning plugin
(the same `ensure_tool` path the gateway uses).

Safety policy: `dangerous` tools are refused unless the server process
was started with `JARVIS_MCP_ALLOW_DANGEROUS=1`. `caution`/`safe` tools
receive exactly the arguments the MCP client sent — including an explicit
`approved: true` when the client chooses to pass one — so the plugin's
own approval gates remain the enforcement point.

MCP 2025-11-25 surface (SDK 2.3.0, verified against the installed
package and by real `ClientSession` round-trips):

* `outputSchema` + `structuredContent`: every advertised tool carries an
  `outputSchema`; dict results are returned as `structuredContent`
  alongside the JSON text content. SDK 2.3.0's `types.Tool` has an
  `output_schema` field and `types.CallToolResult` a
  `structured_content` field, and `ClientSession.call_tool`
  re-validates non-error results against the advertised schema
  (`validate_tool_result` raises on missing/invalid structured
  content), so advertised schemas must validate against real plugin
  payloads. No plugin in this tree declares an output schema:
  `ToolSpec.parameters` is an *input* JSON Schema (only 27 of 115 specs
  declare one) and every handler is annotated `-> dict` /
  `-> dict[str, Any]`. `build_output_schema` therefore honours an
  explicit `parameters["outputSchema"]` if a plugin adds one, maps a
  non-dict return annotation to a `result` property, and otherwise
  derives a permissive object schema (`additionalProperties: true`
  plus the `tool`/`safety` envelope strings this module itself adds).
  A stricter schema derived from *input* parameters would be wrong:
  inputs do not describe outputs, and invented `required` keys would
  fail SDK client validation on real payloads.

* Sampling, two distinct mechanisms:
    - `mcp.sampling.complete` (built-in tool): the server bridges to
      the local `ModelRouter` (`registry.context.models`, backed by
      `ChatBackendRegistry` Ollama/GGUF/transformers), so an MCP client
      with no LLM of its own can request a completion by calling a
      tool. This does NOT use the MCP `sampling/createMessage` wire
      method; it is a plain tool call whose handler is the router.
    - `mcp.sampling.ask_client` (built-in tool): true server-initiated
      MCP sampling. The server sends `sampling/createMessage` over
      `ctx.session` (`send_request` with `CreateMessageRequest`;
      `ServerSession.create_message` still exists in SDK 2.3.0 but is
      deprecated as of protocol 2026-07-28 / SEP-2577, so the direct
      request is used). This only works when the client advertised
      the `sampling` capability — SDK 2.3.0's `ClientSession` does so
      iff a non-default `sampling_callback` was supplied. Capability
      is checked with `ServerSession.check_client_capability` before
      sending; an incapable client gets an honest structured refusal
      pointing at `mcp.sampling.complete`.

* Elicitation: for `caution` tools (and only when the client has not
  already passed `approved: true`) the server asks first, via
  `ctx.session.elicit_form` (`elicitation/create`, form mode), if the
  client advertised the `elicitation` capability (SDK 2.3.0 clients do
  so iff a non-default `elicitation_callback` was supplied).
  `accept` + `approved: true` injects `approved=true` and proceeds;
  `decline`/`cancel`/`approved: false` returns a structured
  `elicitation_declined` payload without executing the tool. When the
  client lacks the capability (or elicitation errors), the server
  declines gracefully to the pre-existing behaviour: the plugin's own
  approval gate decides. Elicitation approval NEVER overrides the
  `dangerous` env gate: dangerous tools stay refused unless
  `JARVIS_MCP_ALLOW_DANGEROUS=1`. URL-mode elicitation is not used.

* Strict output schemas for the two built-in sampling tools (unlike the
  permissive plugin schemas above, whose payloads no spec describes):
  `sampling_complete_output_schema()` / `sampling_ask_client_output_schema()`
  declare `additionalProperties: false`, the `tool`/`safety` envelope as
  required `const`/`enum` values, and a JSON type for every key the
  handlers can emit on success or refusal paths. The handlers normalise
  router/client fields to those types, and SDK 2.3.0's
  `ClientSession.call_tool` re-validates every non-error
  `structuredContent` against them (`validate_tool_result` raises
  `RuntimeError` on a mismatch), so a tampered/buggy payload surfaces as
  a client-side validation error instead of being silently accepted.

* MCP Tasks (2025-11-25, experimental; SEP-1686): NOT supported by
  SDK 2.3.0 — verified symbol-by-symbol against the installed package
  (full evidence in `mcp_tasks_capability()`). The wire types exist
  (`types.Task`, `TaskMetadata`, `CreateTaskResult`, `GetTaskResult`,
  `GetTaskPayloadResult`, `CancelTaskResult`, `ListTasksResult`,
  `ToolExecution.taskSupport`, `ServerTasksCapability`), but:
  `Server.__init__` registers no `tasks/*` handlers and
  `Server.get_capabilities()` never sets `ServerCapabilities.tasks`;
  the per-version `tools/call` result surface in `mcp_types.methods` is
  `CallToolResult` alone (2025-11-25), so `serialize_server_result` /
  `validate_server_result` reject a `CreateTaskResult` payload at every
  known protocol version — the server runner turns that into
  INTERNAL_ERROR and `ClientSession.send_request` raises the same
  `ValidationError` before parsing; `types.GetTaskPayloadResult` is an
  empty stub (`_meta` only); and `ClientSession` has no task helpers
  (`call_tool` takes no task metadata, no get/list/cancel/result
  methods). Task creation therefore cannot round-trip through the SDK,
  so this server advertises no task support (`tasks` capability absent,
  no tool carries `execution.taskSupport`), registers no `tasks/*`
  handlers (they could only report not-found — a fake task store is
  worse than an honest METHOD_NOT_FOUND), refuses any `tools/call`
  carrying `params.task` with a structured `mcp_tasks_unsupported`
  error *without executing the tool*, and leaves synchronous execution
  (no task metadata) unchanged.

* MCP Apps (SEP-1865 / SEP-2133 extension `io.modelcontextprotocol/ui`):
  supported by SDK 2.3.0 — verified symbol-by-symbol against the
  installed package and by real `ClientSession` round-trips (full
  evidence in `mcp_apps_capability()`). `mcp.server.apps` ships
  `EXTENSION_ID`/`APP_MIME_TYPE` (`text/html;profile=mcp-app`),
  an `Apps` extension whose `tool()` decorator stamps
  `_meta.ui.resourceUri` and whose `add_html_resource()`/
  `add_resource()` require `ui://` URIs served with exactly that
  MIME type, plus `client_supports_apps()` (client advertises the
  extension with that MIME type in `mimeTypes`). The low-level
  `Server` used here registers core `resources/list`,
  `resources/templates/list` and `resources/read` handlers and a
  `ResourcesCapability`, and `types.Tool._meta` / `types.Resource`
  / `types.TextResourceContents` carry the UI meta/MIME type on
  the wire at 2025-11-25. This server therefore serves one real UI
  resource, `ui://jarvis/dashboard` (see `dashboard_html()`),
  rendered at *read* time from live registry state, and advertises
  the paired `mcp.dashboard` tool with
  `_meta.ui.resourceUri` pointing at it (the tool also returns the
  same live counts as structured text for clients with no UI
  renderer — SEP-2133 graceful degradation). Nuance, verified by
  execution: the per-version sieve at 2025-11-25 drops
  `ServerCapabilities.extensions` (the v2025 capabilities model
  has no `extensions` field; v2026 does), so the extension id is
  not visible in the 2025-11-25 `initialize` result, while
  `resources/list`, `resources/read` and `tools/list` `_meta.ui`
  round-trip unchanged; at 2026-07-28
  `capabilities.extensions["io.modelcontextprotocol/ui"]` is
  retained. `Apps.add_html_resource()` is not used because it
  captures static HTML at registration, which would freeze the
  counts at server-build time.

The legacy `tools/mcp_tool_server.py` used the pre-2.0 decorator API and
is superseded by this module.
"""

from __future__ import annotations

import argparse
import asyncio
import html
import inspect
import json
import logging
import os
import sys
import warnings
from datetime import datetime, timezone
from typing import Any, Optional

logger = logging.getLogger("jarvis_one.platform.mcp_server")

_ALLOW_DANGEROUS_ENV = "JARVIS_MCP_ALLOW_DANGEROUS"
_TRUE = {"1", "true", "yes", "on"}

# Built-in tools advertised by build_server's on_list_tools only (they are
# not plugin ToolSpecs, so build_tool_definitions stays registry-pure).
SAMPLING_LOCAL_TOOL = "mcp.sampling.complete"
SAMPLING_CLIENT_TOOL = "mcp.sampling.ask_client"
DASHBOARD_TOOL = "mcp.dashboard"

MCP_TASKS_UNSUPPORTED_DECISION = "mcp_tasks_unsupported"

# MCP Apps (SEP-1865 / SEP-2133): wire constants mirroring
# `mcp.server.apps.EXTENSION_ID` / `APP_MIME_TYPE` in SDK 2.3.0
# (asserted equal against the installed SDK in the integration
# tests; `mcp_apps_capability()` re-checks them at runtime).
MCP_APPS_EXTENSION_ID = "io.modelcontextprotocol/ui"
MCP_APP_MIME_TYPE = "text/html;profile=mcp-app"
DASHBOARD_RESOURCE_URI = "ui://jarvis/dashboard"
DASHBOARD_RESOURCE_NAME = "jarvis-dashboard"


def mcp_tasks_capability() -> dict[str, Any]:
    """Documented MCP Tasks capability response for this server.

    SDK 2.3.0 cannot carry MCP Tasks (2025-11-25 experimental) over the
    wire — see the module docstring for the summary and the `evidence`
    list below for the inspected symbols behind that conclusion. The
    server therefore advertises no task support and refuses task-mode
    calls honestly instead of simulating a task store.
    """
    try:
        from importlib.metadata import version as _pkg_version

        sdk_version = _pkg_version("mcp")
    except Exception:  # noqa: BLE001 - report stays useful without metadata
        sdk_version = "unknown"
    return {
        "supported": False,
        "protocol": "2025-11-25 (MCP Tasks, experimental / SEP-1686)",
        "sdk_version": sdk_version,
        "advertised": {
            "server_capabilities_tasks": None,
            "tool_execution_task_support": None,
        },
        "on_task_request": (
            "tools/call carrying params.task is refused with a structured "
            f"{MCP_TASKS_UNSUPPORTED_DECISION} error and the tool is not executed"
        ),
        "on_tasks_methods": "tasks/get|result|cancel|list are not registered (METHOD_NOT_FOUND, -32601)",
        "evidence": [
            "mcp.types provides the wire models: Task, TaskMetadata{ttl}, "
            "CreateTaskResult{task}, GetTaskResult, GetTaskPayloadRequest "
            "(tasks/result), CancelTaskResult, ListTasksResult, "
            "ToolExecution{taskSupport: forbidden|optional|required}, "
            "ServerTasksCapability, ClientTasksCapability.",
            "mcp.server.lowlevel.Server.__init__ registers only its fixed "
            "_spec_requests table (no tasks/* method, no on_* task "
            "callbacks), and Server.get_capabilities() never populates "
            "ServerCapabilities.tasks, so task support is never advertised.",
            "The per-version tools/call result surface in mcp_types.methods "
            "is CallToolResult alone at 2025-11-25 (CallToolResult|"
            "InputRequiredResult at 2026-07-28): serialize_server_result and "
            "validate_server_result reject a CreateTaskResult payload "
            "{'task': {...}} at every KNOWN_PROTOCOL_VERSIONS entry with "
            "ValidationError (CallToolResult.content required). The server "
            "runner's _serialize turns that into INTERNAL_ERROR and "
            "ClientSession.send_request raises the same ValidationError "
            "before parsing, so task creation (tools/call + params.task -> "
            "CreateTaskResult) cannot round-trip through SDK 2.3.0.",
            "types.GetTaskPayloadResult declares only the _meta field — the "
            "original tool-result payload that tasks/result must return has "
            "no SDK model (empty stub).",
            "ClientSession.call_tool accepts no task metadata and the client "
            "exposes no get/list/cancel/result task helpers (only generic "
            "send_request; tasks/* are absent from SPEC_CLIENT_METHODS so "
            "that validation path is skipped, but creation is blocked above).",
            "Server.add_request_handler('tasks/get', ...) would dispatch "
            "(tasks/* are outside the SPEC surface, so the runner dumps "
            "handler BaseModel results unsieved), but with no creatable "
            "tasks such handlers could only ever report not-found; "
            "registering them would be a fake task store, so none are "
            "registered.",
        ],
    }


def mcp_apps_capability() -> dict[str, Any]:
    """Documented MCP Apps capability response for this server.

    Unlike MCP Tasks, MCP Apps *is* supported by SDK 2.3.0 (see the
    module docstring) — this report records the inspected symbols
    behind that conclusion, what this server advertises/serves, and
    the one per-version advertisement gap (the 2025-11-25 sieve
    drops `ServerCapabilities.extensions`). The served dashboard
    resource is generated at read time (`dashboard_html`), never
    from static captured HTML.
    """
    try:
        from importlib.metadata import version as _pkg_version

        sdk_version = _pkg_version("mcp")
    except Exception:  # noqa: BLE001 - report stays useful without metadata
        sdk_version = "unknown"
    sdk_constants_match: Optional[bool] = None
    try:
        from mcp.server.apps import APP_MIME_TYPE as _sdk_mime_type
        from mcp.server.apps import EXTENSION_ID as _sdk_extension_id

        sdk_constants_match = (
            _sdk_mime_type == MCP_APP_MIME_TYPE and _sdk_extension_id == MCP_APPS_EXTENSION_ID
        )
    except Exception:  # noqa: BLE001 - SDK absent: constants are still the SEP wire values
        sdk_constants_match = None
    return {
        "supported": True,
        "protocol": "2025-11-25 core resources + SEP-2133 extension io.modelcontextprotocol/ui (MCP Apps, SEP-1865)",
        "sdk_version": sdk_version,
        "sdk_constants_match": sdk_constants_match,
        "extension_id": MCP_APPS_EXTENSION_ID,
        "mime_type": MCP_APP_MIME_TYPE,
        "resource_uri": DASHBOARD_RESOURCE_URI,
        "tool": DASHBOARD_TOOL,
        "advertised": {
            "server_capabilities_resources": (
                "present (subscribe=False, list_changed=False): set by "
                "Server.get_capabilities() because a resources/list "
                "handler is registered and no resources/subscribe handler is"
            ),
            "server_capabilities_extensions_ui": (
                "Server.extensions['io.modelcontextprotocol/ui'] = {} "
                "(mirrors MCPServer(extensions=[Apps()]) settings()); "
                "retained at 2026-07-28, dropped by the per-version "
                "sieve at 2025-11-25 (v2025 ServerCapabilities has no "
                "extensions field)"
            ),
            "tool_meta_ui": {"resourceUri": DASHBOARD_RESOURCE_URI, "visibility": ["model", "app"]},
            "resource_meta_ui": {
                "csp": {"connectDomains": [], "resourceDomains": []},
                "prefersBorder": True,
            },
        },
        "on_read_resource": (
            "ui://jarvis/dashboard is rendered at read time from live "
            "registry state (dashboard_html); any other URI raises "
            "MCPError INVALID_PARAMS (-32602)"
        ),
        "evidence": [
            "mcp.server.apps (SDK 2.3.0): EXTENSION_ID='io.modelcontextprotocol/ui', "
            "APP_MIME_TYPE='text/html;profile=mcp-app'; Apps.tool() stamps "
            "_meta.ui.resourceUri (+visibility when given) on the tool; "
            "Apps.add_html_resource()/add_resource() require the ui:// scheme and "
            "exactly that MIME type; Apps.tools() raises if a bound resource_uri "
            "has no registered resource; client_supports_apps(ctx) is True only "
            "when the client advertised extensions[EXTENSION_ID] with that MIME "
            "type in its 'mimeTypes' settings.",
            "mcp.server.lowlevel.Server.__init__ accepts on_list_resources, "
            "on_list_resource_templates and on_read_resource and registers them "
            "as resources/list, resources/templates/list and resources/read; "
            "Server.get_capabilities() sets ServerCapabilities.resources iff a "
            "resources/list handler exists (subscribe iff resources/subscribe "
            "exists, listChanged from notification options).",
            "mcp.types provides Resource{uri, mimeType, _meta}, "
            "TextResourceContents{uri, mimeType, text, _meta}, "
            "ResourceTemplate{uriTemplate, mimeType, _meta} and "
            "Tool{_meta: dict} (field 'meta', alias '_meta'), so a tool can "
            "declare _meta.ui.resourceUri and a resource _meta.ui.csp etc. "
            "with no extra SDK surface.",
            "Per-version sieve verified by execution with "
            "mcp_types.methods.serialize_server_result: at 2025-11-25, "
            "tools/list keeps Tool._meta={'ui': {'resourceUri': ...}}, "
            "resources/list keeps mimeType='text/html;profile=mcp-app' and "
            "_meta.ui.csp, and resources/read keeps the TextResourceContents; "
            "the same sieve drops ServerCapabilities.extensions at "
            "2025-11-25 (mcp_types._v2025_11_25.ServerCapabilities has no "
            "extensions field) and retains it at 2026-07-28 "
            "(mcp_types._v2026_07_28.ServerCapabilities does).",
            "ClientSession (SDK 2.3.0) exposes list_resources(), "
            "list_resource_templates() and read_resource(uri); passing "
            "ClientSession(extensions={'io.modelcontextprotocol/ui': "
            "{'mimeTypes': ['text/html;profile=mcp-app']}}) advertises an "
            "Apps-capable client in ClientCapabilities.extensions (the exact "
            "shape client_supports_apps() checks server-side).",
            "Apps.add_html_resource() captures a static HTML string at "
            "registration time, which would freeze dashboard counts at "
            "server-build time; this server therefore uses the low-level "
            "handlers and renders dashboard_html(registry) per read — same "
            "wire format (ui:// URI, APP_MIME_TYPE, _meta.ui), live counts.",
        ],
        "gaps": [
            "No in-iframe two-way app bridge: the dashboard page is a "
            "self-contained, script-free, read-only snapshot rendered "
            "server-side at read time. The ext-apps postMessage tool-call "
            "bridge lives in the host/JS app SDK, not in the SDK 2.3.0 "
            "Python server surface; the paired mcp.dashboard tool stays "
            "callable via tools/call for clients without a UI renderer.",
            "resources/subscribe is not registered (subscribe=False) and "
            "no ResourceTemplates are served (resources/templates/list "
            "returns an empty list).",
        ],
    }


def _refresh_discovery(registry: Any) -> None:
    """Best-effort plugin rediscovery (same guard tools/list uses)."""
    refresh = getattr(registry, "refresh_discovery", None)
    if callable(refresh):
        try:
            refresh()
        except Exception as exc:  # noqa: BLE001
            logger.debug("MCP rediscovery failed: %s", exc)


def _backend_attempt_schema() -> dict[str, Any]:
    """One recorded local-router backend attempt (strict object shape)."""
    return {
        "type": "object",
        "title": "backend attempt",
        "properties": {
            "backend": {"type": "string"},
            "error": {"type": "string"},
        },
        "required": ["backend", "error"],
        "additionalProperties": False,
    }


def sampling_complete_output_schema() -> dict[str, Any]:
    """Strict output schema for `mcp.sampling.complete`.

    Covers every key `complete_via_local_router` can emit (success and
    unavailable/refusal paths) and nothing else: `additionalProperties`
    is false, the envelope is pinned by `const`/`enum`, and every
    property is typed (router fields may be null).
    """
    return {
        "type": "object",
        "title": f"{SAMPLING_LOCAL_TOOL} result",
        "properties": {
            "tool": {"type": "string", "const": SAMPLING_LOCAL_TOOL},
            "safety": {"type": "string", "enum": ["safe"]},
            "source": {"type": "string", "const": "local-model-router"},
            "allowed": {"type": "boolean"},
            "available": {"type": "boolean"},
            "content": {"type": "string"},
            "text": {"type": "string"},
            "backend": {"type": ["string", "null"]},
            "model": {"type": ["string", "null"]},
            "kind": {"type": ["string", "null"]},
            "stop_reason": {"type": ["string", "null"]},
            "error": {"type": "string"},
            "attempts": {"type": "array", "items": _backend_attempt_schema()},
            "routing": {
                "type": ["object", "null"],
                "properties": {
                    "requested": {"type": "string"},
                    "selected": {"type": "string"},
                    "attempts": {"type": "array", "items": _backend_attempt_schema()},
                },
                "required": ["requested", "selected", "attempts"],
                "additionalProperties": False,
            },
        },
        "required": ["tool", "safety", "source"],
        "additionalProperties": False,
    }


def sampling_ask_client_output_schema() -> dict[str, Any]:
    """Strict output schema for `mcp.sampling.ask_client`.

    Covers every key `request_client_sampling` can emit (sampled and
    capability-refusal paths) and nothing else.
    """
    return {
        "type": "object",
        "title": f"{SAMPLING_CLIENT_TOOL} result",
        "properties": {
            "tool": {"type": "string", "const": SAMPLING_CLIENT_TOOL},
            "safety": {"type": "string", "enum": ["safe"]},
            "sampled": {"type": "boolean"},
            "allowed": {"type": "boolean"},
            "model": {"type": ["string", "null"]},
            "role": {"type": ["string", "null"]},
            "stop_reason": {"type": ["string", "null"]},
            "content": {"type": "string"},
            "text": {"type": "string"},
            "error": {"type": "string"},
        },
        "required": ["tool", "safety", "sampled"],
        "additionalProperties": False,
    }


def dashboard_tool_meta() -> dict[str, Any]:
    """`_meta` stamped on the dashboard tool (mirrors `Apps.tool()`).

    `mcp.server.apps.Apps.tool(resource_uri=..., visibility=...)`
    stamps exactly `{"ui": {"resourceUri": ..., "visibility": [...]}}`;
    the low-level handler stamps the same shape via `types.Tool.meta`.
    """
    return {"ui": {"resourceUri": DASHBOARD_RESOURCE_URI, "visibility": ["model", "app"]}}


def dashboard_resource_meta() -> dict[str, Any]:
    """`_meta` stamped on the `ui://` resource (mirrors `add_html_resource`).

    The page is fully self-contained (inline CSS, no scripts, no
    external fetches), so the CSP requested from the host allows no
    connect/resource domains.
    """
    return {"ui": {"csp": {"connectDomains": [], "resourceDomains": []}, "prefersBorder": True}}


def dashboard_output_schema() -> dict[str, Any]:
    """Strict output schema for `mcp.dashboard`.

    Covers exactly the keys `dashboard_status` emits (including the
    task-refusal envelope shape is *not* used here: task-mode calls
    are refused before dispatch with `is_error`, which the SDK
    client does not schema-validate).
    """
    return {
        "type": "object",
        "title": f"{DASHBOARD_TOOL} result",
        "properties": {
            "tool": {"type": "string", "const": DASHBOARD_TOOL},
            "safety": {"type": "string", "enum": ["safe"]},
            "source": {"type": "string", "const": "live-registry"},
            "resource_uri": {"type": "string", "const": DASHBOARD_RESOURCE_URI},
            "plugin_count": {"type": "integer"},
            "plugin_tool_count": {"type": "integer"},
            "builtin_tool_count": {"type": "integer"},
            "tool_count": {"type": "integer"},
            "plugins": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "tool_count": {"type": "integer"},
                    },
                    "required": ["name", "tool_count"],
                    "additionalProperties": False,
                },
            },
            "generated_at": {"type": "string"},
        },
        "required": ["tool", "safety", "source", "resource_uri"],
        "additionalProperties": False,
    }


def dashboard_status(registry: Any) -> dict[str, Any]:
    """Live registry counts for the dashboard, computed per call.

    Reads `registry.plugins` and each plugin's declared `tools()` at
    call time (the same no-setup enumeration `build_tool_definitions`
    uses), so counts reflect the registry as it is when the tool is
    called / the resource is read — never values captured when the
    server was built. Plugins whose `tools()` raises are skipped,
    mirroring `build_tool_definitions`.
    """
    try:
        plugins_map: dict[Any, Any] = dict(getattr(registry, "plugins", {}) or {})
    except Exception:  # noqa: BLE001 - a hostile registry still yields a page
        plugins_map = {}
    rows: list[dict[str, Any]] = []
    spec_names: set[str] = set()
    plugin_tool_count = 0
    for plugin_name in sorted(plugins_map, key=str):
        plugin = plugins_map[plugin_name]
        try:
            specs = list(plugin.tools())
        except Exception as exc:  # noqa: BLE001 - mirror build_tool_definitions
            logger.debug("MCP dashboard: could not list tools for %s: %s", plugin_name, exc)
            continue
        for spec in specs:
            name = spec.get("name") if isinstance(spec, dict) else getattr(spec, "name", None)
            if name:
                spec_names.add(str(name))
        plugin_tool_count += len(specs)
        rows.append({"name": str(plugin_name), "tool_count": len(specs)})
    builtin = [d for d in _builtin_tool_definitions() if d["name"] not in spec_names]
    return {
        "tool": DASHBOARD_TOOL,
        "safety": "safe",
        "source": "live-registry",
        "resource_uri": DASHBOARD_RESOURCE_URI,
        "plugin_count": len(rows),
        "plugin_tool_count": plugin_tool_count,
        "builtin_tool_count": len(builtin),
        "tool_count": plugin_tool_count + len(builtin),
        "plugins": rows,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


def dashboard_html(registry: Any) -> str:
    """Self-contained HTML snapshot of `dashboard_status(registry)`.

    Generated fresh on every `resources/read` of
    `ui://jarvis/dashboard`: no external resources, no scripts — the
    host renders it in a sandboxed iframe under the resource's
    `_meta.ui.csp` (no connect/resource domains). Counts are exposed
    both as visible list items and as `data-field` spans so clients
    (and tests) can read them without parsing prose.
    """
    status = dashboard_status(registry)
    rows = "\n".join(
        f"<tr><td>{html.escape(str(row['name']))}</td><td>{int(row['tool_count'])}</td></tr>"
        for row in status["plugins"]
    )
    generated_at = html.escape(str(status["generated_at"]))
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        "<title>JARVIS ONE Dashboard</title>\n"
        "<style>"
        "body{font-family:system-ui,sans-serif;margin:1rem;color:#111}"
        "table{border-collapse:collapse}td,th{border:1px solid #999;padding:.25rem .5rem;text-align:left}"
        "</style>\n</head>\n<body>\n"
        f'<main data-resource-uri="{html.escape(DASHBOARD_RESOURCE_URI, quote=True)}">\n'
        "<h1>JARVIS ONE Dashboard</h1>\n"
        f'<p>Live server status rendered at read time: '
        f'<time datetime="{generated_at}">{generated_at}</time></p>\n'
        "<ul>\n"
        f'<li>Plugins: <span data-field="plugin_count">{int(status["plugin_count"])}</span></li>\n'
        f'<li>Plugin tools: <span data-field="plugin_tool_count">{int(status["plugin_tool_count"])}</span></li>\n'
        f'<li>Built-in tools: <span data-field="builtin_tool_count">{int(status["builtin_tool_count"])}</span></li>\n'
        f'<li>Advertised tools: <span data-field="tool_count">{int(status["tool_count"])}</span></li>\n'
        "</ul>\n"
        "<table><thead><tr><th>Plugin</th><th>Tools</th></tr></thead>"
        f"<tbody>\n{rows}\n</tbody></table>\n"
        "</main>\n</body>\n</html>\n"
    )


def _str_or_none(value: Any) -> Optional[str]:
    """Normalise a router/client field to the strict-schema string|null."""
    if value is None or isinstance(value, str):
        return value
    return str(value)


def _normalize_attempts(value: Any) -> list[dict[str, str]]:
    """Normalise router failure records to the strict attempt shape."""
    attempts: list[dict[str, str]] = []
    if isinstance(value, (list, tuple)):
        for item in value:
            if isinstance(item, dict):
                attempts.append(
                    {"backend": str(item.get("backend") or ""), "error": str(item.get("error") or "")}
                )
            else:
                attempts.append({"backend": "", "error": str(item)})
    return attempts


def _normalize_routing(value: Any) -> Optional[dict[str, Any]]:
    """Normalise a router `routing` record to the strict-schema shape."""
    if not isinstance(value, dict):
        return None
    return {
        "requested": str(value.get("requested") or "auto"),
        "selected": str(value.get("selected") or ""),
        "attempts": _normalize_attempts(value.get("attempts") or []),
    }


def allow_dangerous_from_env(env: Any = None) -> bool:
    env = os.environ if env is None else env
    return str(env.get(_ALLOW_DANGEROUS_ENV, "")).strip().lower() in _TRUE


def _annotation_json_type(annotation: Any) -> dict[str, Any]:
    """Best-effort JSON Schema fragment for a Python annotation."""
    if annotation is inspect.Parameter.empty or annotation is None:
        return {}
    if annotation is str:
        return {"type": "string"}
    if annotation is bool:
        return {"type": "boolean"}
    if annotation is int:
        return {"type": "integer"}
    if annotation is float:
        return {"type": "number"}
    if annotation is dict:
        return {"type": "object"}
    if annotation is list:
        return {"type": "array"}
    # String annotations (``from __future__ import annotations``) and
    # subscripted generics: match on the textual head, longest first.
    text = str(annotation).lower()
    if "bool" in text:
        return {"type": "boolean"}
    if "dict" in text or "mapping" in text:
        return {"type": "object"}
    if "list" in text or "sequence" in text or "array" in text or "tuple" in text or "set" in text:
        return {"type": "array"}
    if "float" in text or "number" in text:
        return {"type": "number"}
    if "str" in text:
        return {"type": "string"}
    if "int" in text:
        return {"type": "integer"}
    return {}


def build_input_schema(spec: Any) -> dict[str, Any]:
    """Input JSON Schema for one ToolSpec.

    An explicit `parameters` schema wins; otherwise derive properties
    (and required names) from the handler signature — most specs in
    this tree declare no parameters and rely on their handler.
    """
    params = getattr(spec, "parameters", None)
    if isinstance(spec, dict):
        params = spec.get("parameters")
    if isinstance(params, dict) and params.get("type"):
        schema = dict(params)
        schema.setdefault("properties", {})
        return schema
    properties: dict[str, Any] = {}
    required: list[str] = []
    try:
        signature = inspect.signature(getattr(spec, "handler", None))
    except (TypeError, ValueError):
        signature = None
    if signature is not None:
        for pname, param in signature.parameters.items():
            if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
                continue
            properties[pname] = _annotation_json_type(param.annotation)
            if param.default is inspect.Parameter.empty:
                required.append(pname)
    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return schema


def build_output_schema(spec: Any) -> dict[str, Any]:
    """Output JSON Schema for one tool (see module docstring).

    No ToolSpec in this tree declares an output schema, so the derived
    schema is a permissive object: the `tool`/`safety` envelope strings
    this module adds, a typed `result` property only when the handler
    return annotation is a non-dict scalar/sequence type, and
    `additionalProperties: true` for the plugin payload's own keys.
    An explicit `parameters["outputSchema"]` (or `output_schema` /
    `returns` / `return_schema`) is honoured when present.
    """
    if isinstance(spec, dict):
        name = str(spec.get("name") or "tool")
        params = spec.get("parameters") if isinstance(spec.get("parameters"), dict) else {}
        handler = spec.get("handler")
    else:
        name = str(getattr(spec, "name", "tool") or "tool")
        params = spec.parameters if isinstance(getattr(spec, "parameters", None), dict) else {}
        handler = getattr(spec, "handler", None)

    properties: dict[str, Any] = {
        "tool": {"type": "string"},
        "safety": {"type": "string"},
    }
    explicit = None
    for key in ("outputSchema", "output_schema", "return_schema", "returns"):
        candidate = params.get(key)
        if isinstance(candidate, dict) and candidate:
            explicit = candidate
            break
    if explicit is not None:
        if explicit.get("type") in (None, "object"):
            merged = dict(explicit)
            merged.setdefault("type", "object")
            merged.setdefault("properties", {})
            for key, fragment in properties.items():
                merged["properties"].setdefault(key, fragment)
            merged["additionalProperties"] = True
            return merged
        properties["result"] = explicit
        return {
            "type": "object",
            "title": f"{name} result",
            "properties": properties,
            "additionalProperties": True,
        }

    result_fragment: dict[str, Any] = {}
    try:
        annotation = inspect.signature(handler).return_annotation if handler is not None else None
    except (TypeError, ValueError):
        annotation = None
    if annotation is not None and annotation is not inspect.Signature.empty:
        fragment = _annotation_json_type(annotation)
        if fragment.get("type") not in (None, "object"):
            result_fragment = fragment
    if result_fragment:
        properties["result"] = result_fragment
    return {
        "type": "object",
        "title": f"{name} result",
        "properties": properties,
        "additionalProperties": True,
    }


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
            definitions.append(
                {
                    "name": spec.name,
                    "description": spec.description or spec.name,
                    "inputSchema": build_input_schema(spec),
                    "outputSchema": build_output_schema(spec),
                    "safety": spec.safety,
                    "plugin": plugin_name,
                }
            )
    definitions.sort(key=lambda d: d["name"])
    return definitions


def _builtin_tool_definitions() -> list[dict[str, Any]]:
    """Definitions for the built-in tools (server-level only).

    The two sampling tools carry strict output schemas (see
    `sampling_complete_output_schema` / `sampling_ask_client_output_schema`);
    the dashboard tool carries its own strict schema plus the MCP Apps
    `_meta.ui.resourceUri` pointing at `ui://jarvis/dashboard` (see
    `dashboard_tool_meta` / `mcp_apps_capability`). All built-ins
    deliberately have no `execution` field: MCP Tasks are unsupported
    by SDK 2.3.0 (see `mcp_tasks_capability`), so no tool advertises
    `execution.taskSupport`.
    """
    complete_out = sampling_complete_output_schema()
    ask_out = sampling_ask_client_output_schema()
    dashboard_out = dashboard_output_schema()
    return [
        {
            "name": SAMPLING_LOCAL_TOOL,
            "description": (
                "Generate a completion with JARVIS ONE's local model router "
                "(Ollama/GGUF backends). For MCP clients with no LLM of "
                "their own. Pass `prompt` or `messages`."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "prompt": {"type": "string"},
                    "messages": {"type": "array", "items": {"type": "object"}},
                    "system": {"type": "string"},
                    "backend": {"type": "string"},
                    "temperature": {"type": "number"},
                    "max_tokens": {"type": "integer", "minimum": 1},
                },
            },
            "outputSchema": complete_out,
            "safety": "safe",
            "plugin": "mcp_server (built-in)",
        },
        {
            "name": SAMPLING_CLIENT_TOOL,
            "description": (
                "Ask the connected MCP client to produce a completion via "
                "server-initiated MCP sampling (sampling/createMessage). "
                "Requires the client to advertise the sampling capability; "
                "otherwise returns a structured capability refusal."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "prompt": {"type": "string"},
                    "messages": {"type": "array", "items": {"type": "object"}},
                    "system_prompt": {"type": "string"},
                    "system": {"type": "string"},
                    "model": {"type": "string"},
                    "temperature": {"type": "number"},
                    "max_tokens": {"type": "integer", "minimum": 1},
                },
                "required": ["prompt"],
            },
            "outputSchema": ask_out,
            "safety": "safe",
            "plugin": "mcp_server (built-in)",
        },
        {
            "name": DASHBOARD_TOOL,
            "description": (
                "Show live JARVIS ONE status (plugin/tool counts). "
                "UI-capable hosts render ui://jarvis/dashboard; other "
                "clients receive the same live counts as structured text."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {},
            },
            "outputSchema": dashboard_out,
            "safety": "safe",
            "plugin": "mcp_server (built-in)",
            "meta": dashboard_tool_meta(),
        },
    ]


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


# ── capability negotiation helpers (server -> client requests) ───────────


def _session_of(ctx: Any) -> Any:
    session = getattr(ctx, "session", None)
    if session is None and isinstance(ctx, dict):
        session = ctx.get("session")
    return session


def _client_supports(ctx: Any, kind: str) -> bool:
    """True iff the connected client advertised `kind` ("sampling"/"elicitation")."""
    session = _session_of(ctx)
    if session is None:
        return False
    try:
        import mcp.types as types

        if kind == "sampling":
            wanted = types.ClientCapabilities(sampling=types.SamplingCapability())
        else:
            wanted = types.ClientCapabilities(
                elicitation=types.ElicitationCapability(form=types.FormElicitationCapability())
            )
        checker = getattr(session, "check_client_capability", None)
        if callable(checker):
            return bool(checker(wanted))
    except Exception as exc:  # noqa: BLE001 - fall through to attribute probe
        logger.debug("MCP capability check via SDK failed (%s); probing attributes", exc)
    caps = getattr(session, "client_capabilities", None)
    if caps is None:
        return False
    advertised = getattr(caps, kind, None)
    if kind == "elicitation" and advertised is not None:
        return getattr(advertised, "form", None) is not None
    return advertised is not None


def _local_model_router(registry: Any) -> Any:
    """The ModelRouter attached to the plugin context, if any."""
    context = getattr(registry, "context", None)
    for candidate in (
        getattr(context, "models", None),
        getattr(registry, "models", None),
        getattr(context, "model_router", None),
    ):
        if candidate is not None and (
            callable(getattr(candidate, "generate", None)) or callable(getattr(candidate, "chat", None))
        ):
            return candidate
    return None


async def complete_via_local_router(registry: Any, arguments: dict[str, Any]) -> dict[str, Any]:
    """Built-in `mcp.sampling.complete`: completion from the local router."""
    base: dict[str, Any] = {"tool": SAMPLING_LOCAL_TOOL, "safety": "safe", "source": "local-model-router"}
    prompt = str(arguments.get("prompt") or "")
    messages = arguments.get("messages")
    if not prompt.strip() and not (isinstance(messages, list) and messages):
        return {
            **base,
            "allowed": False,
            "available": False,
            "error": "prompt (or a non-empty messages list) is required",
        }
    router = _local_model_router(registry)
    if router is None:
        return {
            **base,
            "allowed": False,
            "available": False,
            "error": "no local model router attached to this server's registry (registry.context.models)",
        }
    kwargs: dict[str, Any] = {}
    if arguments.get("system"):
        kwargs["system"] = str(arguments["system"])
    if arguments.get("temperature") is not None:
        kwargs["temperature"] = float(arguments["temperature"])
    if arguments.get("max_tokens") is not None:
        kwargs["max_tokens"] = int(arguments["max_tokens"])
    backend = str(arguments.get("backend") or "") or None
    if backend:
        kwargs["backend"] = backend
    # Prefer the already-running loopback llama-swap server when reachable so MCP
    # subprocesses never cold-load a duplicate Vulkan GGUF onto the same iGPU.
    if backend is None:
        try:
            import urllib.request as _ureq

            req_msgs = list(messages) if (isinstance(messages, list) and messages) else (
                ([{"role": "system", "content": str(arguments["system"])}] if arguments.get("system") else [])
                + [{"role": "user", "content": prompt}]
            )
            payload_body = {
                "model": "gguf-fast",
                "messages": req_msgs,
                "max_tokens": int(arguments.get("max_tokens") or 128),
                "temperature": float(arguments.get("temperature") or 0.0),
            }
            req = _ureq.Request(
                "http://127.0.0.1:8080/v1/chat/completions",
                data=json.dumps(payload_body).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )

            def _call_swap() -> dict[str, Any]:
                with _ureq.urlopen(req, timeout=60) as resp:
                    return json.loads(resp.read().decode("utf-8"))

            swap_resp = await asyncio.to_thread(_call_swap)
            swap_content = str((((swap_resp.get("choices") or [{}])[0]).get("message") or {}).get("content") or "")
            if swap_content:
                return {
                    **base,
                    "available": True,
                    "backend": "llama-swap",
                    "model": str(swap_resp.get("model") or "gguf-fast"),
                    "kind": "openai_compat",
                    "content": swap_content,
                    "text": swap_content,
                    "stop_reason": "endTurn",
                    "routing": _normalize_routing({"provider": "llama-swap", "model": "gguf-fast"}),
                }
        except Exception as swap_exc:  # noqa: BLE001 - fall back to local ModelRouter
            logger.debug("llama-swap loopback unavailable for mcp.sampling.complete: %s", swap_exc)
    try:
        if isinstance(messages, list) and messages:
            result = await asyncio.wait_for(router.chat(messages, **kwargs), timeout=300)
        else:
            result = await asyncio.wait_for(router.generate(prompt, **kwargs), timeout=300)
    except Exception as exc:  # noqa: BLE001 - honest unavailable payload
        payload = {
            **base,
            "allowed": False,
            "available": False,
            "error": f"{type(exc).__name__}: {exc}",
        }
        normalized_attempts = _normalize_attempts(getattr(exc, "attempts", None))
        if normalized_attempts:
            payload["attempts"] = normalized_attempts
        return payload
    content = str((result or {}).get("content") or (result or {}).get("text") or "")
    return {
        **base,
        "available": bool(content),
        "backend": _str_or_none((result or {}).get("backend")),
        "model": _str_or_none((result or {}).get("model")),
        "kind": _str_or_none((result or {}).get("kind")),
        "content": content,
        "text": content,
        "stop_reason": "endTurn",
        "routing": _normalize_routing((result or {}).get("routing")),
    }


def _sampling_result_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, (list, tuple)):
        return "".join(_sampling_result_text(part) for part in content)
    text = getattr(content, "text", None)
    if isinstance(text, str):
        return text
    if isinstance(content, dict):
        return str(content.get("text") or "")
    return str(content)


async def request_client_sampling(ctx: Any, arguments: dict[str, Any]) -> dict[str, Any]:
    """Built-in `mcp.sampling.ask_client`: server-initiated MCP sampling."""
    base: dict[str, Any] = {"tool": SAMPLING_CLIENT_TOOL, "safety": "safe"}
    prompt = str(arguments.get("prompt") or "")
    raw_messages = arguments.get("messages")
    if not prompt.strip() and not (isinstance(raw_messages, list) and raw_messages):
        return {**base, "sampled": False, "allowed": False, "error": "prompt is required"}
    if not _client_supports(ctx, "sampling"):
        return {
            **base,
            "sampled": False,
            "allowed": False,
            "error": (
                "MCP client did not advertise the sampling capability "
                "(sampling/createMessage unavailable); use the "
                f"{SAMPLING_LOCAL_TOOL} tool for a completion from the "
                "server's local model router instead"
            ),
        }
    session = _session_of(ctx)
    try:
        import mcp.types as types

        messages: list[Any] = []
        if isinstance(raw_messages, list) and raw_messages:
            for item in raw_messages:
                if isinstance(item, dict):
                    role = item.get("role") if item.get("role") in ("user", "assistant") else "user"
                    text = str(item.get("content") or "")
                else:
                    role, text = "user", str(item)
                messages.append(
                    types.SamplingMessage(role=role, content=types.TextContent(type="text", text=text))
                )
        else:
            messages.append(
                types.SamplingMessage(role="user", content=types.TextContent(type="text", text=prompt))
            )
        system_prompt = arguments.get("system_prompt") or arguments.get("system")
        model_hint = str(arguments.get("model") or "") or None
        params = types.CreateMessageRequestParams(
            messages=messages,
            max_tokens=int(arguments.get("max_tokens") or 256),
            system_prompt=str(system_prompt) if system_prompt else None,
            temperature=float(arguments["temperature"]) if arguments.get("temperature") is not None else None,
            model_preferences=(
                types.ModelPreferences(hints=[types.ModelHint(name=model_hint)]) if model_hint else None
            ),
        )
        send_request = getattr(session, "send_request", None)
        if callable(send_request):
            result = await asyncio.wait_for(
                send_request(types.CreateMessageRequest(params=params), types.CreateMessageResult),
                timeout=300,
            )
        else:  # pragma: no cover - SDK 2.3.0 ServerSession always has send_request
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                result = await asyncio.wait_for(
                    session.create_message(
                        messages,
                        max_tokens=params.max_tokens,
                        system_prompt=params.system_prompt,
                        temperature=params.temperature,
                        model_preferences=params.model_preferences,
                    ),
                    timeout=300,
                )
    except Exception as exc:  # noqa: BLE001 - surface as structured refusal, not a crash
        return {**base, "sampled": False, "allowed": False, "error": f"{type(exc).__name__}: {exc}"}
    text = _sampling_result_text(getattr(result, "content", None))
    return {
        **base,
        "sampled": True,
        "model": _str_or_none(getattr(result, "model", None)),
        "role": _str_or_none(getattr(result, "role", None)),
        "stop_reason": _str_or_none(getattr(result, "stop_reason", None)),
        "content": text,
        "text": text,
    }


async def elicit_tool_approval(
    ctx: Any, tool_name: str, spec: Any, arguments: dict[str, Any]
) -> Optional[bool]:
    """Form elicitation for a caution tool.

    Returns True (approved), False (declined/cancelled), or None when
    elicitation is unavailable — capability absent or transport error —
    meaning "fall through to the plugin's own approval gate".
    """
    if not _client_supports(ctx, "elicitation"):
        return None
    session = _session_of(ctx)
    if session is None:
        return None
    try:
        message = (
            f"JARVIS ONE MCP: approve running {tool_name} "
            f"(safety={getattr(spec, 'safety', '?')}) with arguments "
            f"{json.dumps(arguments, default=str)[:400]}?"
        )
        schema = {
            "type": "object",
            "properties": {
                "approved": {
                    "type": "boolean",
                    "title": f"Approve {tool_name}",
                    "description": "True runs the tool; false blocks it without executing.",
                }
            },
            "required": ["approved"],
        }
        related = getattr(ctx, "request_id", None)
        elicit_form = getattr(session, "elicit_form", None) or getattr(session, "elicit", None)
        if callable(elicit_form):
            result = await asyncio.wait_for(elicit_form(message, schema, related), timeout=300)
        else:  # pragma: no cover - SDK 2.3.0 ServerSession has elicit_form
            import mcp.types as types

            result = await asyncio.wait_for(
                session.send_request(
                    types.ElicitRequest(
                        params=types.ElicitRequestFormParams(message=message, requested_schema=schema)
                    ),
                    types.ElicitResult,
                ),
                timeout=300,
            )
    except Exception as exc:  # noqa: BLE001 - graceful: plugin gate still applies
        logger.debug("MCP elicitation for %s unavailable: %s", tool_name, exc)
        return None
    action = getattr(result, "action", None)
    if action != "accept":
        return False
    content = getattr(result, "content", None) or {}
    return bool(content.get("approved"))


def build_server(registry: Any, *, allow_dangerous: bool = False) -> Any:
    """Build the low-level MCP Server bound to a registry (SDK 2.x API)."""
    import mcp.types as types
    from mcp.server.lowlevel import Server

    async def on_list_tools(ctx: Any, params: Any) -> Any:
        _refresh_discovery(registry)
        definitions = build_tool_definitions(registry)
        known = {d["name"] for d in definitions}
        definitions.extend(b for b in _builtin_tool_definitions() if b["name"] not in known)
        definitions.sort(key=lambda d: d["name"])
        return types.ListToolsResult(
            tools=[
                types.Tool(
                    name=d["name"],
                    description=d["description"],
                    input_schema=d["inputSchema"],
                    output_schema=d.get("outputSchema"),
                    meta=d.get("meta"),
                )
                for d in definitions
            ]
        )

    async def on_list_resources(ctx: Any, params: Any) -> Any:
        # MCP Apps (SEP-1865): one concrete ui:// resource. Registering
        # this handler is also what makes Server.get_capabilities()
        # advertise ServerCapabilities.resources (SDK 2.3.0).
        return types.ListResourcesResult(
            resources=[
                types.Resource(
                    name=DASHBOARD_RESOURCE_NAME,
                    title="JARVIS ONE Dashboard",
                    uri=DASHBOARD_RESOURCE_URI,
                    description=(
                        "Live JARVIS ONE status page (plugin/tool counts), "
                        "rendered server-side at read time."
                    ),
                    mime_type=MCP_APP_MIME_TYPE,
                    meta=dashboard_resource_meta(),
                )
            ]
        )

    async def on_list_resource_templates(ctx: Any, params: Any) -> Any:
        # Honest empty list: the dashboard is a concrete resource URI,
        # not a template; no uriTemplate is served.
        return types.ListResourceTemplatesResult(resource_templates=[])

    async def on_read_resource(ctx: Any, params: Any) -> Any:
        uri = str(getattr(params, "uri", "") or "")
        if uri != DASHBOARD_RESOURCE_URI:
            from mcp.shared.exceptions import MCPError

            raise MCPError(
                code=getattr(types, "INVALID_PARAMS", -32602),
                message=f"Resource not found: {uri}",
                data={"uri": uri},
            )
        _refresh_discovery(registry)
        return types.ReadResourceResult(
            contents=[
                types.TextResourceContents(
                    uri=DASHBOARD_RESOURCE_URI,
                    mime_type=MCP_APP_MIME_TYPE,
                    text=dashboard_html(registry),
                )
            ]
        )

    async def on_call_tool(ctx: Any, params: Any) -> Any:
        arguments = dict(getattr(params, "arguments", None) or {})
        if getattr(params, "task", None) is not None:
            # MCP Tasks are unsupported by SDK 2.3.0 (see
            # mcp_tasks_capability()): refuse task-mode execution
            # honestly and do not execute the tool. Synchronous calls
            # (no task metadata) are unaffected.
            payload = {
                "allowed": False,
                "decision": MCP_TASKS_UNSUPPORTED_DECISION,
                "error": (
                    "MCP Tasks (2025-11-25 experimental task execution) are "
                    "not supported by MCP SDK 2.3.0: tools/call cannot return "
                    "a CreateTaskResult through the SDK surface, so no task "
                    "was created and the tool was not executed — retry "
                    "without task metadata for synchronous execution"
                ),
                "tool": params.name,
                "safety": (
                    "safe"
                    if params.name in (SAMPLING_LOCAL_TOOL, SAMPLING_CLIENT_TOOL, DASHBOARD_TOOL)
                    else "unknown"
                ),
            }
        elif params.name == SAMPLING_LOCAL_TOOL:
            payload = await complete_via_local_router(registry, arguments)
        elif params.name == SAMPLING_CLIENT_TOOL:
            payload = await request_client_sampling(ctx, arguments)
        elif params.name == DASHBOARD_TOOL:
            _refresh_discovery(registry)
            payload = dashboard_status(registry)
        else:
            payload = None
            spec = None
            ensure_tool = getattr(registry, "ensure_tool", None)
            if callable(ensure_tool):
                try:
                    spec = await ensure_tool(params.name)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("MCP ensure_tool(%s) failed before call: %s", params.name, exc)
            safety = getattr(spec, "safety", None) if spec is not None else None
            # Elicitation gate: caution tools only, only when the client
            # has not already asserted approval, and never as a bypass
            # for the dangerous env gate handled in call_tool_by_name.
            if safety == "caution" and arguments.get("approved") is not True:
                decision = await elicit_tool_approval(ctx, params.name, spec, arguments)
                if decision is False:
                    payload = {
                        "allowed": False,
                        "decision": "elicitation_declined",
                        "reason": (
                            "the MCP client declined the elicitation approval "
                            f"prompt for {params.name}; tool was not executed"
                        ),
                        "tool": params.name,
                        "safety": safety,
                    }
                elif decision is True:
                    arguments = {**arguments, "approved": True}
            if payload is None:
                payload = await call_tool_by_name(
                    registry, params.name, arguments, allow_dangerous=allow_dangerous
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

    server = Server(
        "jarvis-one",
        version=__version__,
        on_list_tools=on_list_tools,
        on_call_tool=on_call_tool,
        on_list_resources=on_list_resources,
        on_list_resource_templates=on_list_resource_templates,
        on_read_resource=on_read_resource,
    )
    # SEP-2133: advertise the MCP Apps extension exactly as
    # MCPServer(extensions=[Apps()]) would (settings() == {}). At
    # 2025-11-25 the per-version sieve drops `extensions` from the
    # initialize result; at 2026-07-28 it is retained. The ui://
    # resource + tool _meta.ui round-trip at every version.
    try:
        server.extensions[MCP_APPS_EXTENSION_ID] = {}
    except Exception as exc:  # noqa: BLE001 - older SDK without the attribute
        logger.debug("MCP Apps: server has no extensions dict to advertise on: %s", exc)
    return server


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


def wrap_http_security(
    app: Any,
    *,
    allowed_origins: Optional[set[str]] = None,
    allowed_hosts: Optional[set[str]] = None,
    bearer_token: Optional[str] = None,
) -> Any:
    """MCP 2026-07-28 HTTP hardening: loopback Host & Origin checks (403), constant-time Bearer auth & method headers."""
    import hmac
    from starlette.middleware.base import BaseHTTPMiddleware
    from starlette.responses import JSONResponse

    hosts = {h.lower() for h in (allowed_hosts or {"127.0.0.1", "localhost", "::1", "[::1]", "testserver"})}
    origins = allowed_origins or {
        "http://127.0.0.1",
        "http://localhost",
        "http://127.0.0.1:8000",
        "http://localhost:8000",
        "http://127.0.0.1:8765",
        "http://localhost:8765",
        "http://127.0.0.1:8766",
        "http://localhost:8766",
    }
    token = (bearer_token if bearer_token is not None else os.environ.get("JARVIS_MCP_TOKEN", "")).strip()

    class _MCPSecurityMiddleware(BaseHTTPMiddleware):
        async def dispatch(self, request: Any, call_next: Any) -> Any:
            raw_host = str(request.headers.get("host") or "").strip().lower()
            host = raw_host[: raw_host.find("]") + 1] if raw_host.startswith("[") and "]" in raw_host else (raw_host.split(":", 1)[0] if raw_host.count(":") == 1 else raw_host)
            if host and host not in hosts:
                return JSONResponse(
                    {"error": "host_forbidden", "detail": f"Non-localhost Host rejected: {raw_host}"},
                    status_code=403,
                )
            origin = str(request.headers.get("origin") or "").strip().rstrip("/")
            if origin and origin not in origins:
                return JSONResponse(
                    {"error": "origin_forbidden", "detail": f"Cross-origin MCP request rejected: {origin}"},
                    status_code=403,
                )
            if token:
                auth = str(request.headers.get("authorization") or "")
                expected = f"Bearer {token}"
                if not hmac.compare_digest(auth.encode("utf-8"), expected.encode("utf-8")):
                    return JSONResponse({"error": "unauthorized", "detail": "Valid bearer token required"}, status_code=401)
            # Echo/tag MCP 2026-07-28 routing metadata when present
            response = await call_next(request)
            response.headers.setdefault("MCP-Protocol-Version", str(request.headers.get("mcp-protocol-version") or "2026-07-28"))
            if request.headers.get("mcp-method"):
                response.headers.setdefault("Mcp-Method", str(request.headers["mcp-method"]))
            if request.headers.get("mcp-name"):
                response.headers.setdefault("Mcp-Name", str(request.headers["mcp-name"]))
            return response

    app.add_middleware(_MCPSecurityMiddleware)
    return app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jarvis-mcp", description="JARVIS ONE MCP server")
    parser.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8766)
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
        len(definitions) + len(_builtin_tool_definitions()), args.transport, allow_dangerous,
    )

    if args.transport == "stdio":
        asyncio.run(_run_stdio(server))
        return 0

    import uvicorn

    app = server.streamable_http_app(host=args.host)
    wrap_http_security(app)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

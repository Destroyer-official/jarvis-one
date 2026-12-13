"""
Security plugin — Burp Suite via the Model Context Protocol.

Bridges a locally running Burp Suite AI-Agent MCP server into JARVIS tools with
three hard rules:

1. **Deny by default.** Targets must be in the scope allowlist before any tool
   call that names a URL or host is forwarded.
2. **Passive by default.** Active request tools stay disabled until
   `allow_active: true` *and* the caller passes `approved: true`.
3. **No secrets in output.** Every result is redacted (cookies, auth headers,
   tokens) before it is returned, and every call is written to a JSONL audit
   log.

The plugin never pretends the MCP server is reachable: when Burp is not
running, tools return `available: false` with the connection error.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

import yaml

from jarvis_one.platform.auditlog import SecurityAuditLog
from jarvis_one.platform.mcp_client import (
    MCP_SDK_AVAILABLE,
    MCPError,
    MCPSSEClient,
)
from jarvis_one.platform.paths import REPO_ROOT
from jarvis_one.platform.plugin import JarvisPlugin, PluginContext, ToolSpec
from jarvis_one.platform.redaction import redact
from jarvis_one.platform.security_scope import ScopePolicy

logger = logging.getLogger("jarvis_one.plugins.security_burp")

DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "mcp_url": "http://127.0.0.1:9876/sse",
    "scope_file": "configs/security_scope.yaml",
    "audit_log": "data/logs/security_audit.jsonl",
    "allow_active": False,
    "require_approval": True,
    "connect_timeout": 10.0,
    "call_timeout": 60.0,
}

# Read-only Burp tools. Everything else defaults to "active" (denied).
_READ_EXACT = frozenset(
    {
        "scope_check",
        "site_map",
        "site_map_regex",
        "proxy_http_history",
        "proxy_http_history_regex",
        "proxy_websocket_history",
        "burp_version",
        "version",
        "get_config",
        "project_options",
        "cookie_jar",
        "session_handling",
        "server_info",
    }
)
_READ_PREFIXES = (
    "get_",
    "list_",
    "read_",
    "search_",
    "export_",
    "config_",
    "status",
    "health",
)
_WRITE_HINTS = (
    "issue_create",
    "issue_update",
    "issue_delete",
    "issue_",
    "annotation",
    "comment",
    "scope_add",
    "scope_remove",
    "scope_update",
    "project_",
    "save_",
    "load_",
)
_ACTIVE_HINTS = (
    "http1_",
    "http2_",
    "http_",
    "request",
    "repeater",
    "intruder",
    "scan",
    "crawl",
    "fuzz",
    "payload",
    "attack",
    "send_",
    "collaborator",
    "oob",
    "sqlmap",
    "nuclei",
)


def classify_tool(name: str) -> dict[str, Any]:
    """Classify a remote tool as read / write / active.

    Unknown tools are treated as active: the safe default is to require an
    explicit action rather than silently send traffic.
    """
    base = (name or "").strip().lower()
    if base.startswith("burp_"):
        base = base[len("burp_") :]
    if base in _READ_EXACT or base.startswith(_READ_PREFIXES):
        return {
            "name": name,
            "class": "read",
            "requires_approval": False,
            "reason": "read-only Burp state",
        }
    if any(hint in base for hint in _WRITE_HINTS):
        return {
            "name": name,
            "class": "write",
            "requires_approval": True,
            "reason": "modifies Burp state",
        }
    if any(hint in base for hint in _ACTIVE_HINTS):
        return {
            "name": name,
            "class": "active",
            "requires_approval": True,
            "reason": "sends traffic or launches a scan",
        }
    return {
        "name": name,
        "class": "active",
        "requires_approval": True,
        "reason": "unrecognised tool; treated as active (deny by default)",
    }


def _resolve(path_value: str) -> Path:
    path = Path(path_value)
    return path if path.is_absolute() else REPO_ROOT / path


def _load_plugins_file(settings: Mapping[str, Any]) -> dict[str, Any]:
    plugins_section = settings.get("plugins") or {}
    if not isinstance(plugins_section, Mapping):
        return {}
    config_path = plugins_section.get("config")
    if not config_path:
        return {}
    location = _resolve(str(config_path))
    if not location.exists():
        return {}
    try:
        payload = yaml.safe_load(location.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not read %s: %s", location, exc)
        return {}
    entry = (payload.get("plugins") or {}).get("security_burp") if isinstance(payload, Mapping) else None
    return dict(entry) if isinstance(entry, Mapping) else {}


class BurpSecurityPlugin(JarvisPlugin):
    name = "security_burp"
    version = "1.0.0"
    capabilities = ("security", "burp", "web")

    def __init__(self) -> None:
        self._ctx: Optional[PluginContext] = None
        self.enabled = False
        self.mcp_url = DEFAULTS["mcp_url"]
        self.allow_active = False
        self.require_approval = True
        self.connect_timeout = float(DEFAULTS["connect_timeout"])
        self.call_timeout = float(DEFAULTS["call_timeout"])
        self.scope = ScopePolicy()
        self.audit: Optional[SecurityAuditLog] = None
        self._client: Optional[MCPSSEClient] = None
        self._last_error: Optional[str] = None
        self._remote_tools: list[dict[str, Any]] = []
        self.client_factory: Callable[[], Any] = self._default_client_factory

    # ── lifecycle ──────────────────────────────────────────────────────────

    async def setup(self, context: PluginContext) -> None:
        self._ctx = context
        settings = context.settings or {}

        cfg = dict(DEFAULTS)
        cfg.update(_load_plugins_file(settings))
        cfg.update(dict(settings.get("security_burp") or {}))

        self.enabled = bool(cfg.get("enabled", False))
        self.mcp_url = str(cfg.get("mcp_url") or DEFAULTS["mcp_url"])
        self.allow_active = bool(cfg.get("allow_active", False))
        self.require_approval = bool(cfg.get("require_approval", True))
        self.connect_timeout = float(cfg.get("connect_timeout", 10.0))
        self.call_timeout = float(cfg.get("call_timeout", 60.0))

        self.scope = ScopePolicy.from_file(_resolve(str(cfg.get("scope_file", DEFAULTS["scope_file"]))))
        if self.scope.load_error:
            logger.warning("Security scope: %s", self.scope.load_error)

        self.audit = SecurityAuditLog(_resolve(str(cfg.get("audit_log", DEFAULTS["audit_log"]))))
        logger.info(
            "Security plugin ready: enabled=%s url=%s scope_hosts=%d allow_active=%s",
            self.enabled,
            self.mcp_url,
            len(self.scope.allowed_hosts),
            self.allow_active,
        )

    async def teardown(self) -> None:
        client = self._client
        self._client = None
        if client is not None:
            try:
                await client.close()
            except Exception as exc:  # noqa: BLE001
                logger.debug("MCP client close failed: %s", exc)

    # ── tools ──────────────────────────────────────────────────────────────

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name="security.status",
                description=(
                    "Report Burp MCP configuration, scope policy and connection "
                    "state. Does not contact Burp unless probe=true."
                ),
                handler=self._tool_status,
                parameters={
                    "type": "object",
                    "properties": {"probe": {"type": "boolean"}},
                    "required": [],
                },
                safety="safe",
                category="security",
            ),
            ToolSpec(
                name="security.scope_check",
                description="Check whether a URL or host is inside the authorized scope.",
                handler=self._tool_scope_check,
                parameters={
                    "type": "object",
                    "properties": {
                        "target": {"type": "string"},
                        "scheme": {"type": "string", "description": "Scheme for bare hosts"},
                    },
                    "required": ["target"],
                },
                safety="safe",
                category="security",
            ),
            ToolSpec(
                name="security.tools",
                description=(
                    "List tools exposed by the Burp MCP server, with a read / "
                    "write / active classification."
                ),
                handler=self._tool_list_tools,
                parameters={"type": "object", "properties": {}, "required": []},
                safety="safe",
                category="security",
            ),
            ToolSpec(
                name="security.call",
                description=(
                    "Call a Burp MCP tool. Out-of-scope targets are blocked; "
                    "active/write tools require allow_active and approved=true."
                ),
                handler=self._tool_call,
                parameters={
                    "type": "object",
                    "properties": {
                        "tool": {"type": "string", "description": "Remote MCP tool name"},
                        "arguments": {"type": "object"},
                        "approved": {
                            "type": "boolean",
                            "description": "Explicit approval for active/write tools",
                        },
                        "dry_run": {
                            "type": "boolean",
                            "description": "Evaluate policy without contacting Burp",
                        },
                    },
                    "required": ["tool"],
                },
                safety="dangerous",
                category="security",
            ),
            ToolSpec(
                name="security.audit_tail",
                description="Return the most recent security audit records.",
                handler=self._tool_audit_tail,
                parameters={
                    "type": "object",
                    "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 1000}},
                    "required": [],
                },
                safety="safe",
                category="security",
            ),
        ]

    # ── client ─────────────────────────────────────────────────────────────

    def _default_client_factory(self) -> MCPSSEClient:
        return MCPSSEClient(
            self.mcp_url,
            name="burp",
            connect_timeout=self.connect_timeout,
            call_timeout=self.call_timeout,
        )

    async def _ensure_client(self) -> Optional[Any]:
        if self._client is not None and getattr(self._client, "connected", False):
            return self._client

        if self._client is not None:
            try:
                await self._client.close()
            except Exception:  # noqa: BLE001
                pass
            self._client = None

        client = self.client_factory()
        try:
            await client.connect()
        except MCPError as exc:
            self._last_error = str(exc)
            logger.warning("Burp MCP unavailable: %s", exc)
            return None
        except Exception as exc:  # noqa: BLE001
            self._last_error = f"unexpected connection error: {exc}"
            logger.warning("Burp MCP unavailable: %s", exc)
            return None

        self._client = client
        self._last_error = None
        return client

    def _normalize_remote_name(self, tool: str) -> str:
        name = (tool or "").strip()
        known = {entry.get("name") for entry in self._remote_tools}
        if name in known:
            return name
        if name.startswith("burp_"):
            stripped = name[len("burp_") :]
            if not known or stripped in known:
                return stripped
        return name

    # ── audit / events ─────────────────────────────────────────────────────

    def _audit(self, **kwargs: Any) -> dict[str, Any]:
        if self.audit is None:
            return {}
        return self.audit.write(source="security_burp", **kwargs)

    async def _publish(self, event_type: str, payload: dict[str, Any]) -> None:
        events = getattr(self._ctx, "events", None) if self._ctx else None
        if events is None:
            return
        try:
            await events.publish(event_type, payload, source=self.name)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Failed to publish %s: %s", event_type, exc)

    @staticmethod
    def _scope_payload(decisions: list[Any]) -> list[dict[str, Any]]:
        return [decision.to_dict() for decision in decisions]

    # ── handlers ───────────────────────────────────────────────────────────

    async def _tool_status(self, probe: bool = False) -> dict[str, Any]:
        status: dict[str, Any] = {
            "enabled": self.enabled,
            "sdk_available": MCP_SDK_AVAILABLE,
            "mcp_url": self.mcp_url,
            "connected": bool(self._client is not None and getattr(self._client, "connected", False)),
            "allow_active": self.allow_active,
            "require_approval": self.require_approval,
            "scope": self.scope.to_dict(),
            "audit_log": None if self.audit is None else str(self.audit.path),
            "last_error": self._last_error,
            "cached_tools": len(self._remote_tools),
        }
        if self._client is not None and getattr(self._client, "connected", False):
            status["server_info"] = getattr(self._client, "server_info", {})

        if probe:
            if not self.enabled:
                status["probe"] = {
                    "attempted": False,
                    "reason": "plugin disabled; set enabled: true in configs/plugins.yaml",
                }
                return status
            client = await self._ensure_client()
            if client is None:
                status["probe"] = {"attempted": True, "connected": False, "error": self._last_error}
                return status
            try:
                tools = await client.list_tools(timeout=self.call_timeout)
            except MCPError as exc:
                self._last_error = str(exc)
                status["probe"] = {"attempted": True, "connected": True, "error": str(exc)}
                return status
            self._remote_tools = tools
            status["connected"] = True
            status["server_info"] = getattr(client, "server_info", {})
            status["probe"] = {"attempted": True, "connected": True, "tools": len(tools)}
        return status

    async def _tool_scope_check(self, target: str, scheme: str = "https") -> dict[str, Any]:
        raw = (target or "").strip()
        if not raw:
            return {"error": "target must not be empty", "scope": self.scope.to_dict()}
        if "://" in raw:
            decision = self.scope.check_url(raw)
        else:
            decision = self.scope.check_host(raw, scheme=scheme or "https")
        return {
            "target": raw,
            **decision.to_dict(),
            "scope": self.scope.to_dict(),
        }

    async def _tool_list_tools(self) -> dict[str, Any]:
        if not self.enabled:
            return {
                "available": False,
                "reason": "plugin disabled; set enabled: true in configs/plugins.yaml",
                "tools": [],
            }
        client = await self._ensure_client()
        if client is None:
            return {"available": False, "error": self._last_error, "tools": []}
        try:
            tools = await client.list_tools(timeout=self.call_timeout)
        except MCPError as exc:
            self._last_error = str(exc)
            return {"available": False, "error": str(exc), "tools": []}

        self._remote_tools = tools
        classified = []
        for tool in tools:
            info = classify_tool(tool["name"])
            classified.append({**tool, "class": info["class"], "requires_approval": info["requires_approval"]})
        return {
            "available": True,
            "count": len(classified),
            "tools": redact(classified),
            "server_info": getattr(client, "server_info", {}),
        }

    async def _tool_call(
        self,
        tool: str,
        arguments: Optional[dict[str, Any]] = None,
        approved: bool = False,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        remote = self._normalize_remote_name(tool)
        info = classify_tool(remote)
        args = arguments or {}
        if not isinstance(args, Mapping):
            return {"allowed": False, "decision": "invalid_arguments", "error": "arguments must be an object"}

        decisions = self.scope.scan_arguments(args)
        blocked = [decision for decision in decisions if not decision.in_scope]
        base = {
            "tool": remote,
            "requested_tool": tool,
            "classification": info["class"],
            "requires_approval": info["requires_approval"],
            "scope": self._scope_payload(decisions),
        }

        if blocked:
            detail = "; ".join(decision.reason for decision in blocked)
            self._audit(tool=remote, decision="blocked_scope", arguments=args, outcome="blocked", detail=detail)
            await self._publish("security.audit", {"tool": remote, "decision": "blocked_scope", "detail": detail})
            return {**base, "allowed": False, "decision": "blocked_scope", "reason": detail}

        if info["class"] == "active" and not self.allow_active:
            reason = "active tools are disabled (allow_active: false)"
            self._audit(tool=remote, decision="blocked_policy", arguments=args, outcome="blocked", detail=reason)
            await self._publish("security.audit", {"tool": remote, "decision": "blocked_policy", "detail": reason})
            return {**base, "allowed": False, "decision": "blocked_policy", "reason": reason}

        if info["requires_approval"] and self.require_approval and not approved:
            reason = f"{info['class']} tool requires approved=true for this call"
            self._audit(tool=remote, decision="approval_required", arguments=args, outcome="blocked", detail=reason)
            await self._publish("security.audit", {"tool": remote, "decision": "approval_required", "detail": reason})
            return {**base, "allowed": False, "decision": "approval_required", "reason": reason}

        if dry_run:
            self._audit(tool=remote, decision="dry_run", arguments=args, outcome="ok", detail="policy passed")
            return {**base, "allowed": True, "decision": "dry_run", "reason": "policy passed; Burp not contacted"}

        if not self.enabled:
            reason = "plugin disabled; set enabled: true in configs/plugins.yaml"
            self._audit(tool=remote, decision="disabled", arguments=args, outcome="blocked", detail=reason)
            return {**base, "allowed": False, "decision": "disabled", "reason": reason}

        client = await self._ensure_client()
        if client is None:
            self._audit(
                tool=remote,
                decision="unavailable",
                arguments=args,
                outcome="error",
                detail=self._last_error,
            )
            return {
                **base,
                "allowed": True,
                "decision": "unavailable",
                "available": False,
                "error": self._last_error,
            }

        try:
            result = await client.call_tool(remote, dict(args), timeout=self.call_timeout)
        except MCPError as exc:
            duration = int((time.perf_counter() - started) * 1000)
            self._audit(
                tool=remote,
                decision="error",
                arguments=args,
                outcome="error",
                detail=str(exc),
                duration_ms=duration,
            )
            await self._publish("security.audit", {"tool": remote, "decision": "error", "detail": str(exc)})
            return {**base, "allowed": True, "decision": "error", "available": True, "error": str(exc)}

        duration = int((time.perf_counter() - started) * 1000)
        safe_result = redact(result)
        self._audit(
            tool=remote,
            decision="allowed",
            arguments=args,
            outcome="ok",
            duration_ms=duration,
            extra={"is_error": bool(result.get("is_error"))},
        )
        await self._publish(
            "security.audit",
            {"tool": remote, "decision": "allowed", "duration_ms": duration},
        )
        return {
            **base,
            "allowed": True,
            "decision": "allowed",
            "available": True,
            "duration_ms": duration,
            "result": safe_result,
        }

    async def _tool_audit_tail(self, limit: int = 50) -> dict[str, Any]:
        if self.audit is None:
            return {"records": [], "path": None}
        records = self.audit.tail(limit=limit)
        return {"records": records, "count": len(records), "path": str(self.audit.path)}


# Export the plugin class for discovery
Plugin = BurpSecurityPlugin

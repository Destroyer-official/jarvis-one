"""Unit tests for the Burp security plugin and its safety primitives."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from jarvis_one.platform.auditlog import SecurityAuditLog
from jarvis_one.platform.events import EventBus
from jarvis_one.platform.mcp_client import MCPCallError
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.redaction import REDACTED, UNREDACTABLE, redact
from jarvis_one.platform.registry import PluginRegistry
from jarvis_one.platform.security_scope import ScopePolicy
from jarvis_one.plugins.security_burp.plugin import BurpSecurityPlugin, classify_tool


def make_context(**settings) -> PluginContext:
    return PluginContext(settings=settings, events=EventBus())


SCOPE_YAML = """
version: 1
allowed_schemes: [http, https]
allow_private_networks: true
allow_active: false
require_approval: true
allowed_hosts:
  - localhost
  - 127.0.0.1
  - "*.lab.example.test"
  - staging.example.com
"""


def write_scope(tmp_path: Path) -> Path:
    path = tmp_path / "scope.yaml"
    path.write_text(SCOPE_YAML, encoding="utf-8")
    return path


def make_plugin(tmp_path: Path, **overrides) -> BurpSecurityPlugin:
    plugin = BurpSecurityPlugin()
    settings = {
        "security_burp": {
            "enabled": True,
            "mcp_url": "http://127.0.0.1:9876/sse",
            "scope_file": str(write_scope(tmp_path)),
            "audit_log": str(tmp_path / "audit.jsonl"),
            **overrides,
        }
    }
    asyncio.run(plugin.setup(make_context(**settings)))
    return plugin


class FakeClient:
    def __init__(self, *, tools=None, result=None, error=None):
        self.connected = False
        self.server_info = {"name": "fake-burp", "version": "1.0"}
        self.tools = tools or []
        self.result = result or {"is_error": False, "content": [], "text": "ok", "structured": None}
        self.error = error
        self.calls: list[tuple[str, dict]] = []

    async def connect(self) -> None:
        self.connected = True

    async def close(self) -> None:
        self.connected = False

    async def list_tools(self, timeout=None):
        self.connected = True
        return self.tools

    async def call_tool(self, name, arguments=None, timeout=None):
        self.calls.append((name, dict(arguments or {})))
        if self.error is not None:
            raise self.error
        return self.result


# ── redaction ───────────────────────────────────────────────────────────────

def test_redact_sensitive_keys_and_headers():
    payload = {
        "request": {
            "Authorization": "Bearer super-secret-token",
            "Cookie": "session=abcdef",
            "X-API-Key": "key-123",
        },
        "raw": (
            "GET / HTTP/1.1\n"
            "Authorization: Bearer raw-token\n"
            "Cookie: sid=xyz\n"
            "Proxy-Authorization: Basic dXNlcjpwYXNz\n"
        ),
        "safe": "hello",
    }
    cleaned = redact(payload)
    assert cleaned["request"]["Authorization"] == REDACTED
    assert cleaned["request"]["Cookie"] == REDACTED
    assert cleaned["request"]["X-API-Key"] == REDACTED
    assert "raw-token" not in cleaned["raw"]
    assert "sid=xyz" not in cleaned["raw"]
    assert "dXNlcjpwYXNz" not in cleaned["raw"]
    assert cleaned["safe"] == "hello"


def test_redact_caps_large_values():
    cleaned = redact({"items": list(range(300)), "text": "x" * 10000}, max_items=10, max_string=100)
    assert len(cleaned["items"]) == 11
    assert cleaned["items"][-1].startswith("[TRUNCATED")
    assert len(cleaned["text"]) <= 100


def test_redact_whitespace_padded_sensitive_keys():
    payload = {
        " Authorization ": "Bearer padded-token",
        " Cookie\n": "sid=padded",
        "\tX-API-Key ": "key-1",
        "access_token ": "tok-1",
        "PASSWORD\t": "hunter2",
        b"client_secret": "shh",
        " Authorization2": "not-a-sensitive-key",
        "safe": "hello",
    }
    cleaned = redact(payload)
    # Original key text is preserved; only the value is replaced.
    assert cleaned[" Authorization "] == REDACTED
    assert cleaned[" Cookie\n"] == REDACTED
    assert cleaned["\tX-API-Key "] == REDACTED
    assert cleaned["access_token "] == REDACTED
    assert cleaned["PASSWORD\t"] == REDACTED
    assert cleaned["client_secret"] == REDACTED
    assert cleaned[" Authorization2"] == "not-a-sensitive-key"
    assert cleaned["safe"] == "hello"
    assert "padded-token" not in json.dumps(cleaned)
    assert "sid=padded" not in json.dumps(cleaned)


def test_redact_depth_truncation_caps_nesting_and_cycles():
    deep = {"l1": {"l2": {"l3": {"l4": {"password": "deep-secret"}}}}}
    cleaned = redact(deep, max_depth=2)
    assert cleaned["l1"]["l2"]["l3"] == "[TRUNCATED: depth]"
    assert "deep-secret" not in json.dumps(cleaned)

    assert redact([[["x"]]], max_depth=1) == [["[TRUNCATED: depth]"]]

    cyclic: dict = {"password": "cycle-secret"}
    cyclic["self"] = cyclic
    cleaned_cycle = redact(cyclic, max_depth=4)
    assert "cycle-secret" not in json.dumps(cleaned_cycle)
    assert "[TRUNCATED: depth]" in json.dumps(cleaned_cycle)


def test_redact_model_dump_objects():
    class GoodModel:
        def model_dump(self):
            return {"Authorization": "Bearer dump-token", "ok": 1, "nested": {"Cookie": "sid=1"}}

    assert redact(GoodModel()) == {
        "Authorization": REDACTED,
        "ok": 1,
        "nested": {"Cookie": REDACTED},
    }

    class ChainModel:
        def model_dump(self):
            return GoodModel()

    assert redact(ChainModel())["Authorization"] == REDACTED


def test_redact_raising_model_dump_falls_back_to_str():
    class BadDump:
        def model_dump(self):
            raise RuntimeError("boom")

        def __str__(self):
            return "Bearer abc123"

    assert redact(BadDump()) == "Bearer [REDACTED]"

    class RaisingProperty:
        @property
        def model_dump(self):
            raise RuntimeError("boom")

        def __str__(self):
            return "prop-str"

    assert redact(RaisingProperty()) == "prop-str"

    class NonCallableDump:
        model_dump = "not-callable"

        def __str__(self):
            return "plain"

    assert redact(NonCallableDump()) == "plain"


def test_redact_unredactable_and_self_referential_model_dump():
    class BothBad:
        def model_dump(self):
            raise RuntimeError("boom")

        def __str__(self):
            raise RuntimeError("no str")

    assert redact(BothBad()) == UNREDACTABLE

    class SelfDump:
        def model_dump(self):
            return self

        def __str__(self):
            return "self-str"

    assert redact(SelfDump()) == "self-str"


# ── scope policy ────────────────────────────────────────────────────────────

def make_policy(tmp_path: Path, **overrides) -> ScopePolicy:
    payload = {
        "version": 1,
        "allowed_schemes": ["http", "https"],
        "allow_private_networks": True,
        "allowed_hosts": ["localhost", "127.0.0.1", "*.lab.example.test", "staging.example.com"],
    }
    payload.update(overrides)
    return ScopePolicy.from_mapping(payload)


def test_scope_exact_wildcard_and_denied(tmp_path):
    policy = make_policy(tmp_path)
    assert policy.check_url("https://staging.example.com/login").in_scope
    assert policy.check_url("http://app.lab.example.test:8080/x").in_scope
    assert not policy.check_url("https://lab.example.test/").in_scope  # apex not matched
    denied = policy.check_url("https://evil.example.com/")
    assert not denied.in_scope
    assert "allowlist" in denied.reason


def test_scope_scheme_and_private_network_rules(tmp_path):
    policy = make_policy(tmp_path, allowed_schemes=["https"])
    assert not policy.check_url("http://staging.example.com/").in_scope

    strict = make_policy(tmp_path, allow_private_networks=False)
    assert not strict.check_url("http://127.0.0.1:8000/").in_scope
    assert not strict.check_url("http://localhost/").in_scope


def test_scope_scan_arguments_finds_urls_and_dedupes(tmp_path):
    policy = make_policy(tmp_path)
    args = {
        "url": "https://staging.example.com/a",
        "notes": "see https://staging.example.com/a and https://evil.example.com/b",
    }
    decisions = policy.scan_arguments(args)
    hosts = sorted({d.host for d in decisions})
    assert hosts == ["evil.example.com", "staging.example.com"]
    assert any(not d.in_scope for d in decisions)


def test_scope_missing_file_is_reported(tmp_path):
    policy = ScopePolicy.from_file(tmp_path / "missing.yaml")
    assert policy.load_error
    assert not policy.check_url("https://staging.example.com/").in_scope


# ── tool classification ─────────────────────────────────────────────────────

def test_classify_tools():
    assert classify_tool("scope_check")["class"] == "read"
    assert classify_tool("site_map_regex")["class"] == "read"
    assert classify_tool("proxy_http_history")["class"] == "read"
    assert classify_tool("http1_request")["class"] == "active"
    assert classify_tool("repeater_send")["class"] == "active"
    assert classify_tool("issue_create")["class"] == "write"
    assert classify_tool("mystery_tool")["class"] == "active"
    assert classify_tool("mystery_tool")["requires_approval"] is True
    assert classify_tool("burp_scope_check")["class"] == "read"


# ── plugin registration ─────────────────────────────────────────────────────

def test_security_plugin_is_discovered():
    reg = PluginRegistry(make_context())
    discovered = reg.discover()
    assert "security_burp" in discovered
    assert isinstance(reg.plugins["security_burp"], BurpSecurityPlugin)


def test_security_tools_are_declared(tmp_path):
    plugin = make_plugin(tmp_path)
    assert {spec.name for spec in plugin.tools()} == {
        "security.status",
        "security.scope_check",
        "security.tools",
        "security.call",
        "security.audit_tail",
    }
    call_spec = next(spec for spec in plugin.tools() if spec.name == "security.call")
    assert call_spec.safety == "dangerous"


# ── status / scope handlers ─────────────────────────────────────────────────

def test_status_and_scope_check(tmp_path):
    plugin = make_plugin(tmp_path)
    status = asyncio.run(plugin._tool_status())
    assert status["enabled"] is True
    assert status["connected"] is False
    assert status["scope"]["entries"] == 4

    inside = asyncio.run(plugin._tool_scope_check("https://staging.example.com/"))
    assert inside["in_scope"] is True

    outside = asyncio.run(plugin._tool_scope_check("https://example.org/"))
    assert outside["in_scope"] is False

    bare = asyncio.run(plugin._tool_scope_check("localhost", scheme="http"))
    assert bare["in_scope"] is True


def test_status_probe_with_fake_client(tmp_path):
    plugin = make_plugin(tmp_path)
    fake = FakeClient(tools=[{"name": "scope_check", "description": "", "input_schema": {}}])
    plugin.client_factory = lambda: fake

    status = asyncio.run(plugin._tool_status(probe=True))
    assert status["probe"]["connected"] is True
    assert status["probe"]["tools"] == 1
    assert status["connected"] is True


# ── the call gate ───────────────────────────────────────────────────────────

def test_call_blocks_out_of_scope_before_contacting_burp(tmp_path):
    plugin = make_plugin(tmp_path)
    fake = FakeClient()
    plugin.client_factory = lambda: fake

    result = asyncio.run(plugin._tool_call("proxy_http_history", {"url": "https://evil.example.com/"}))
    assert result["allowed"] is False
    assert result["decision"] == "blocked_scope"
    assert fake.calls == []


def test_call_blocks_bare_host_under_arbitrary_key(tmp_path):
    # Regression: a bare host under a non-target key ("callback") previously
    # produced no scope decision and sailed through the Burp call path.
    plugin = make_plugin(tmp_path)
    fake = FakeClient()
    plugin.client_factory = lambda: fake

    result = asyncio.run(plugin._tool_call("site_map", {"callback": "evil.com"}))
    assert result["allowed"] is False
    assert result["decision"] == "blocked_scope"
    assert fake.calls == []


def test_call_blocks_active_tool_by_default(tmp_path):
    plugin = make_plugin(tmp_path)
    fake = FakeClient()
    plugin.client_factory = lambda: fake

    result = asyncio.run(
        plugin._tool_call(
            "http1_request",
            {"url": "https://staging.example.com/"},
            approved=True,
        )
    )
    assert result["decision"] == "blocked_policy"
    assert fake.calls == []


def test_call_requires_approval_for_active_tools(tmp_path):
    plugin = make_plugin(tmp_path, allow_active=True)
    fake = FakeClient()
    plugin.client_factory = lambda: fake

    result = asyncio.run(plugin._tool_call("http1_request", {"url": "https://staging.example.com/"}))
    assert result["decision"] == "approval_required"
    assert fake.calls == []

    approved = asyncio.run(
        plugin._tool_call(
            "http1_request",
            {"url": "https://staging.example.com/"},
            approved=True,
        )
    )
    assert approved["decision"] == "allowed"
    assert fake.calls[0][0] == "http1_request"


def test_read_tool_is_allowed_and_redacted(tmp_path):
    plugin = make_plugin(tmp_path)
    fake = FakeClient(
        result={
            "is_error": False,
            "content": [{"type": "text", "text": "Authorization: Bearer leaked-token"}],
            "text": "Authorization: Bearer leaked-token",
            "structured": {"headers": {"Cookie": "sid=abc"}},
        }
    )
    plugin.client_factory = lambda: fake

    result = asyncio.run(plugin._tool_call("proxy_http_history", {"url": "https://staging.example.com/"}))
    assert result["decision"] == "allowed"
    assert "leaked-token" not in json.dumps(result)
    assert "sid=abc" not in json.dumps(result)
    assert fake.calls[0][0] == "proxy_http_history"


def test_dry_run_does_not_contact_burp(tmp_path):
    plugin = make_plugin(tmp_path)
    fake = FakeClient()
    plugin.client_factory = lambda: fake

    result = asyncio.run(plugin._tool_call("site_map", {}, dry_run=True))
    assert result["decision"] == "dry_run"
    assert result["allowed"] is True
    assert fake.calls == []


def test_disabled_plugin_blocks_calls(tmp_path):
    plugin = make_plugin(tmp_path, enabled=False)
    fake = FakeClient()
    plugin.client_factory = lambda: fake

    result = asyncio.run(plugin._tool_call("site_map", {}))
    assert result["decision"] == "disabled"
    assert fake.calls == []


def test_call_reports_remote_errors(tmp_path):
    plugin = make_plugin(tmp_path)
    fake = FakeClient(error=MCPCallError("burp rejected the call"))
    plugin.client_factory = lambda: fake

    result = asyncio.run(plugin._tool_call("site_map", {}))
    assert result["decision"] == "error"
    assert result["available"] is True
    assert "rejected" in result["error"]


def test_call_reports_unavailable_when_connection_fails(tmp_path):
    plugin = make_plugin(tmp_path)

    class FailingClient(FakeClient):
        async def connect(self):
            raise MCPCallError("connection refused")

    plugin.client_factory = lambda: FailingClient()
    result = asyncio.run(plugin._tool_call("site_map", {}))
    assert result["decision"] == "unavailable"
    assert result["available"] is False
    assert "refused" in result["error"]


# ── audit ───────────────────────────────────────────────────────────────────

def test_audit_records_calls_without_secrets(tmp_path):
    plugin = make_plugin(tmp_path)
    fake = FakeClient()
    plugin.client_factory = lambda: fake

    asyncio.run(
        plugin._tool_call(
            "proxy_http_history",
            {
                "url": "https://staging.example.com/",
                "headers": {"Authorization": "Bearer secret-token"},
            },
        )
    )

    audit_path = tmp_path / "audit.jsonl"
    text = audit_path.read_text(encoding="utf-8")
    assert "proxy_http_history" in text
    assert "secret-token" not in text

    record = json.loads(text.strip().splitlines()[-1])
    assert record["decision"] == "allowed"
    assert record["source"] == "security_burp"
    assert record["arguments"]["headers"]["Authorization"] == REDACTED

    tail = asyncio.run(plugin._tool_audit_tail(limit=5))
    assert tail["count"] == 1
    assert tail["records"][0]["tool"] == "proxy_http_history"


def test_audit_log_rotates(tmp_path):
    path = tmp_path / "audit.jsonl"
    log = SecurityAuditLog(path, max_bytes=200)
    for index in range(6):
        log.write(tool="site_map", decision="allowed", detail=f"record-{index}")
    archives = list(tmp_path.glob("audit.*.jsonl"))
    assert archives, "expected at least one rotated audit file"


# ── gateway surface ─────────────────────────────────────────────────────────

def test_gateway_exposes_security_routes():
    from jarvis_one.gateway.app import app

    paths = app.openapi()["paths"]
    for path in (
        "/api/security/status",
        "/api/security/scope_check",
        "/api/security/tools",
        "/api/security/call",
        "/api/security/audit",
    ):
        assert path in paths


# ── scope host normalization (ports / brackets in YAML entries) ────────────

def test_scope_policy_normalizes_port_and_brackets_in_allowlist():
    policy = ScopePolicy.from_mapping(
        {
            "allowed_hosts": ["localhost:8080", "[::1]:9000", "*.Example.TEST:8443"],
            "allowed_schemes": ["http", "https"],
        }
    )
    assert policy.check_host("localhost").in_scope is True
    assert policy.check_host("localhost:8080").in_scope is True
    assert policy.check_host("[::1]").in_scope is True
    assert policy.check_host("api.example.test").in_scope is True
    assert policy.check_host("example.test").in_scope is False  # apex not matched by wildcard
    assert policy.check_host("evil.com").in_scope is False

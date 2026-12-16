"""Gateway TrustedHost (DNS-rebinding) guard + docs token gating.

Behavior pinned here:

* TrustedHostMiddleware: loopback hosts (127.0.0.1, localhost, ::1/[::1],
  testserver) pass; any other Host header (e.g. evil.com) gets
  400 "Invalid host header" — before the bearer-token gate, and whether or
  not a token is configured. Extra hosts can be allowlisted via settings
  gateway.allowed_hosts or JARVIS__GATEWAY__ALLOWED_HOSTS.
* Token gate: when a bearer token IS configured, /openapi.json and /docs
  require it (401 without, 200 with) just like /api/*. When no token is
  configured they stay public, unchanged. The console (/) and static
  assets (/ui/*) and /api/health stay open in both modes.
* Short tokens (<16 chars): validate_bind_auth stays warn-only (it logs a
  warning but does not refuse to start, even on a non-loopback bind).
"""

from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient

from jarvis_one.gateway import state as gw_state
from jarvis_one.gateway.app import (
    _extra_trusted_hosts,
    _sanitize_trusted_host,
    _trusted_hosts_from_raw,
    app,
)

TOKEN = "test-token-1234567890abcdef"  # >= 16 chars


@pytest.fixture(autouse=True)
def _clean_auth_state(monkeypatch):
    """No token / no extra hosts unless a test opts back in.

    Settings {} also hides any gateway.auth_token / allowed_hosts left in
    the lifespan-loaded settings, so each test controls auth purely via
    the env vars it sets.
    """
    monkeypatch.delenv("JARVIS_GATEWAY_TOKEN", raising=False)
    monkeypatch.delenv("JARVIS__GATEWAY__AUTH_TOKEN", raising=False)
    monkeypatch.delenv("JARVIS__GATEWAY__ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("JARVIS_GATEWAY_ALLOWED_HOSTS", raising=False)
    monkeypatch.setitem(gw_state._state, "settings", {})
    yield


@pytest.fixture(scope="module")
def client():
    # Lifespan on: /api/health needs the lifespan-populated state to be 200.
    with TestClient(app) as test_client:
        yield test_client


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


# ── allowlist helpers ───────────────────────────────────────────────────────

@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Example.COM:8000", "example.com"),
        ("example.com", "example.com"),
        ("[::1]:8000", "[::1]"),
        ("[::1]", "[::1]"),
        ("::1", "::1"),
        ("*.Example.com:8443", "*.example.com"),
        ("*.example.com", "*.example.com"),
        ("*", None),  # bare wildcard would disable the guard: dropped
        ("", None),
        (None, None),
        ("bad*pattern.com", None),
        ("*example.com", None),
    ],
)
def test_sanitize_trusted_host(raw, expected):
    assert _sanitize_trusted_host(raw) == expected


def test_extra_trusted_hosts_from_settings():
    settings = {"gateway": {"allowed_hosts": ["a.test", "b.test:1234", "*"]}}
    assert _extra_trusted_hosts(settings) == ["a.test", "b.test"]
    # Comma/whitespace string form (env-var shape).
    assert _trusted_hosts_from_raw("a.test, b.test") == ["a.test", "b.test"]
    # Bare IPv6 gets the bracketed twin Starlette's parser produces.
    assert _trusted_hosts_from_raw("2001:db8::1") == ["2001:db8::1", "[2001:db8::1]"]
    assert _extra_trusted_hosts({}) == []
    assert _extra_trusted_hosts({"gateway": {}}) == []
    assert _extra_trusted_hosts(None) == []


# ── TrustedHostMiddleware (DNS-rebinding guard) ─────────────────────────────

def test_evil_host_is_400(client):
    for path in ("/", "/api/health", "/openapi.json"):
        resp = client.get(path, headers={"Host": "evil.com"})
        assert resp.status_code == 400, path
        assert resp.text == "Invalid host header"


@pytest.mark.parametrize(
    "host",
    ["127.0.0.1", "127.0.0.1:8000", "localhost", "localhost:3000",
     "testserver", "[::1]", "[::1]:8000"],
)
def test_loopback_hosts_pass(client, host):
    resp = client.get("/", headers={"Host": host})
    assert resp.status_code == 200, host


def test_bare_ipv6_host_header_is_malformed(client):
    # RFC 7230 requires brackets around IP literals; Starlette's parser
    # rejects a bare "::1" Host header outright (400) before matching.
    resp = client.get("/", headers={"Host": "::1"})
    assert resp.status_code == 400


def test_evil_host_400_precedes_token_gate(client, monkeypatch):
    monkeypatch.setenv("JARVIS_GATEWAY_TOKEN", TOKEN)
    # No bearer token + evil host on a gated route: host wins (400, not 401).
    resp = client.get("/api/status", headers={"Host": "evil.com"})
    assert resp.status_code == 400
    # With a valid token the host is still rejected.
    resp = client.get(
        "/api/status", headers={"Host": "evil.com", **_auth(TOKEN)}
    )
    assert resp.status_code == 400


def test_allowed_hosts_extra_from_settings(client, monkeypatch):
    monkeypatch.setitem(
        gw_state._state,
        "settings",
        {"gateway": {"allowed_hosts": ["jarvis.example.test", "*.lab.example.test"]}},
    )
    assert client.get("/", headers={"Host": "jarvis.example.test"}).status_code == 200
    assert client.get("/", headers={"Host": "host.lab.example.test"}).status_code == 200
    # Defaults still allowed alongside the extras.
    assert client.get("/", headers={"Host": "localhost"}).status_code == 200
    # Non-listed hosts (incl. the bare parent of a wildcard) still rejected.
    assert client.get("/", headers={"Host": "lab.example.test"}).status_code == 400
    assert client.get("/", headers={"Host": "other.example.test"}).status_code == 400
    assert client.get("/", headers={"Host": "evil.com"}).status_code == 400


def test_allowed_hosts_extra_from_env(client, monkeypatch):
    monkeypatch.setenv("JARVIS__GATEWAY__ALLOWED_HOSTS", "env-only.example.test")
    assert client.get("/", headers={"Host": "env-only.example.test"}).status_code == 200
    assert client.get("/", headers={"Host": "evil.com"}).status_code == 400


# ── docs/schema gating behind the bearer token ──────────────────────────────

def test_openapi_and_docs_require_token_when_configured(client, monkeypatch):
    monkeypatch.setenv("JARVIS_GATEWAY_TOKEN", TOKEN)

    for path in ("/openapi.json", "/docs"):
        resp = client.get(path)
        assert resp.status_code == 401, path
        assert resp.headers.get("www-authenticate") == "Bearer"
        assert resp.json() == {"detail": "unauthorized: valid bearer token required"}
        assert client.get(path, headers=_auth("wrong")).status_code == 401
        assert client.get(path, headers=_auth(TOKEN)).status_code == 200

    # The schema really is served to an authorized caller.
    schema = client.get("/openapi.json", headers=_auth(TOKEN)).json()
    assert schema["info"]["title"] == "JARVIS ONE Gateway"


def test_openapi_and_docs_public_when_no_token(client):
    assert client.get("/openapi.json").status_code == 200
    assert client.get("/docs").status_code == 200


def test_console_static_and_health_always_open(client, monkeypatch):
    for token in (None, TOKEN):
        if token is None:
            monkeypatch.delenv("JARVIS_GATEWAY_TOKEN", raising=False)
        else:
            monkeypatch.setenv("JARVIS_GATEWAY_TOKEN", token)
        root = client.get("/")
        assert root.status_code == 200
        assert "JARVIS ONE Console" in root.text
        assert client.get("/ui/app.js").status_code == 200  # static stays open
        assert client.get("/api/health").status_code == 200  # healthcheck exempt


def test_api_gate_unchanged_when_token_configured(client, monkeypatch):
    monkeypatch.setenv("JARVIS_GATEWAY_TOKEN", TOKEN)
    assert client.get("/api/status").status_code == 401
    assert client.get("/api/status", headers=_auth("wrong")).status_code == 401
    assert client.get("/api/status", headers=_auth(TOKEN)).status_code == 200


# ── short-token warning is warn-only (pinned) ───────────────────────────────

def test_short_token_warns_but_does_not_block_startup(monkeypatch, caplog):
    monkeypatch.setenv("JARVIS_GATEWAY_TOKEN", "short123")  # 8 chars < 16
    with caplog.at_level(logging.WARNING, logger="jarvis_one.gateway"):
        gw_state.validate_bind_auth("127.0.0.1")  # must not raise
    assert "short (<16 chars)" in caplog.text
    assert any(
        r.name == "jarvis_one.gateway" and r.levelno == logging.WARNING
        for r in caplog.records
    )
    # Warn-only even for the non-loopback bind: a short token still counts
    # as a configured token for the fail-closed check (no RuntimeError).
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="jarvis_one.gateway"):
        gw_state.validate_bind_auth("0.0.0.0")  # must not raise
    assert "short (<16 chars)" in caplog.text


@pytest.mark.parametrize(
    ("token", "warns"),
    [("0123456789abcde", True), ("0123456789abcdef", False), (TOKEN, False)],
)
def test_token_length_warning_boundary(monkeypatch, caplog, token, warns):
    monkeypatch.setenv("JARVIS_GATEWAY_TOKEN", token)
    with caplog.at_level(logging.WARNING, logger="jarvis_one.gateway"):
        gw_state.validate_bind_auth("127.0.0.1")
    assert ("short (<16 chars)" in caplog.text) is warns

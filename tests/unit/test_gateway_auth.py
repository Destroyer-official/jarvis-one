"""Gateway bearer-token auth: helpers + HTTP/WS gate behavior."""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from jarvis_one.gateway import state as gw_state
from jarvis_one.gateway.app import app

TOKEN = "test-token-1234567890abcdef"


# ── helpers ─────────────────────────────────────────────────────────────────

def test_bearer_token_parsing():
    assert gw_state.bearer_token({"authorization": "Bearer abc"}) == "abc"
    assert gw_state.bearer_token({"Authorization": "bearer abc"}) == "abc"
    assert gw_state.bearer_token({"authorization": "Basic abc"}) == ""
    assert gw_state.bearer_token({}) == ""
    assert gw_state.bearer_token({"authorization": "Bearer"}) == ""


def test_token_authorized_open_when_unconfigured(monkeypatch):
    monkeypatch.delenv("JARVIS_GATEWAY_TOKEN", raising=False)
    monkeypatch.delenv("JARVIS__GATEWAY__AUTH_TOKEN", raising=False)
    monkeypatch.setattr(gw_state, "_state", {})
    assert gw_state.token_authorized("") is True
    assert gw_state.token_authorized("anything") is True


def test_token_authorized_checks_configured(monkeypatch):
    monkeypatch.setenv("JARVIS_GATEWAY_TOKEN", TOKEN)
    monkeypatch.setattr(gw_state, "_state", {})
    assert gw_state.token_authorized(TOKEN) is True
    assert gw_state.token_authorized("wrong") is False
    assert gw_state.token_authorized("") is False
    # Non-ASCII input must not raise (bytes comparison).
    assert gw_state.token_authorized("tökén-üñïçødé") is False


def test_is_loopback_host():
    for host in ("127.0.0.1", "127.0.0.2", "::1", "localhost", "LOCALHOST"):
        assert gw_state.is_loopback_host(host) is True
    for host in ("0.0.0.0", "::", "192.168.1.5", "10.0.0.1", "", "example.com"):
        assert gw_state.is_loopback_host(host) is False


def test_validate_bind_auth(monkeypatch):
    monkeypatch.delenv("JARVIS_GATEWAY_TOKEN", raising=False)
    monkeypatch.delenv("JARVIS__GATEWAY__AUTH_TOKEN", raising=False)
    monkeypatch.setattr(gw_state, "_state", {})
    gw_state.validate_bind_auth("127.0.0.1")  # loopback: fine without token
    with pytest.raises(RuntimeError, match="refusing to bind"):
        gw_state.validate_bind_auth("0.0.0.0")
    monkeypatch.setenv("JARVIS_GATEWAY_TOKEN", TOKEN)
    gw_state.validate_bind_auth("0.0.0.0")  # token present: fine


# ── HTTP + WS gate (integration) ────────────────────────────────────────────

@pytest.fixture(scope="module")
def client():
    os.environ["JARVIS_GATEWAY_TOKEN"] = TOKEN
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        os.environ.pop("JARVIS_GATEWAY_TOKEN", None)


def test_health_is_exempt(client):
    assert client.get("/api/health").status_code == 200


def test_api_requires_token(client):
    resp = client.get("/api/status")
    assert resp.status_code == 401
    assert resp.headers.get("www-authenticate") == "Bearer"
    assert client.get("/api/status", headers={"Authorization": "Bearer wrong"}).status_code == 401
    ok = client.get("/api/status", headers={"Authorization": f"Bearer {TOKEN}"})
    assert ok.status_code == 200


def test_options_preflight_not_gated(client):
    resp = client.options(
        "/api/status",
        headers={
            "Origin": "http://127.0.0.1:8000",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert resp.status_code != 401


def test_websocket_requires_token(client):
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/ws/auth-tests") as ws:
            ws.send_text("{}")


def test_websocket_accepts_query_token(client):
    with client.websocket_connect(f"/api/ws/auth-tests?token={TOKEN}") as ws:
        ws.send_text('{"type": "ping", "message": "hello"}')
        data = ws.receive_json()
        assert isinstance(data, dict)

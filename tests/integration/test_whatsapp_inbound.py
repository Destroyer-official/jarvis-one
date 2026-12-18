"""Integration: POST /api/whatsapp/inbound through the real gateway lifespan.

The real plugin registry is used (lifespan on). Before the first inbound
call triggers lazy plugin setup, the registry context is pointed at fake
memory/models/tool-runner/resolver services and a ``whatsapp`` settings
section (enabled, allowlist, tmp audit log), so the route exercises the
real ``whatsapp.inbound`` handler end-to-end without touching real models
or tools. A gateway token is configured, so the bearer gate and the
plugin's fail-closed token check both engage.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from jarvis_one.gateway import state as gw_state
from jarvis_one.gateway.app import app

pytestmark = [pytest.mark.integration, pytest.mark.slow]

TOKEN = "test-gateway-token-1234567890abcdef"
OWNER = "447911123456"
OWNER_JID = f"{OWNER}@s.whatsapp.net"
STRANGER_JID = "447000000000@s.whatsapp.net"
CODE_RE = re.compile(r"\b([0-9A-HJKMNP-TV-Z]{8})\b")


class FakeMemory:
    def recall(self, session_id, query, top_k=5):
        return [SimpleNamespace(summary="User likes tea", content="User likes tea")][:top_k]

    def health(self):
        return {"archival_vector": "ok"}


class FakeModels:
    __jarvis_router__ = True

    async def chat(self, messages, system=None, **kwargs):
        return {"content": "model reply over whatsapp"}


class FakeRunner:
    def __init__(self):
        self.calls = []

    async def __call__(self, tool, **kwargs):
        self.calls.append((tool, dict(kwargs)))
        if tool == "system.notify":
            if not kwargs.get("approved"):
                return {
                    "allowed": False,
                    "decision": "approval_required",
                    "reason": "system.notify requires approved=true",
                }
            return {"allowed": True, "executed": True, "detail": "notified"}
        return {"allowed": True, "executed": True, "tool": tool}


async def _fake_resolver(name):
    if name == "schedules.list":
        async def handler():
            return {"jobs": []}

        return SimpleNamespace(safety="safe", handler=handler)
    safety = {"system.info": "safe", "system.notify": "caution"}.get(name)
    if safety is None:
        return None
    return SimpleNamespace(safety=safety, handler=lambda **kw: {})


@pytest.fixture(scope="module")
def client():
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


def _auth():
    return {"Authorization": f"Bearer {TOKEN}"}


def test_whatsapp_inbound_end_to_end(client, monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_GATEWAY_TOKEN", TOKEN)
    monkeypatch.delenv("JARVIS__GATEWAY__AUTH_TOKEN", raising=False)

    registry = gw_state.get_plugin_registry()
    assert registry is not None
    ctx = registry.context
    originals = {
        "models": ctx.models,
        "memory": ctx.memory,
        "tool_runner": ctx.tool_runner,
        "tool_resolver": ctx.tool_resolver,
    }
    runner = FakeRunner()
    ctx.models = FakeModels()
    ctx.memory = FakeMemory()
    ctx.tool_runner = runner
    ctx.tool_resolver = _fake_resolver
    ctx.settings["whatsapp"] = {
        "enabled": True,
        "require_approval": True,
        "allow_from": [OWNER],
        "self_number": OWNER,
        "bridge_url": "http://127.0.0.1:18082",
        "audit_log": str(tmp_path / "logs" / "whatsapp_audit.jsonl"),
    }
    try:
        # Gateway token gate: no bearer token -> 401 before the route.
        unauthenticated = client.post(
            "/api/whatsapp/inbound",
            json={"from": OWNER_JID, "chatId": OWNER_JID, "text": "/help", "messageId": "a1"},
        )
        assert unauthenticated.status_code == 401

        help_reply = client.post(
            "/api/whatsapp/inbound",
            json={"from": OWNER_JID, "chatId": OWNER_JID, "text": "/help", "messageId": "a2"},
            headers=_auth(),
        )
        assert help_reply.status_code == 200, help_reply.text
        assert "/run" in help_reply.json()["reply"]
        assert help_reply.json()["decision"] == "help"

        stranger = client.post(
            "/api/whatsapp/inbound",
            json={"from": STRANGER_JID, "chatId": STRANGER_JID, "text": "/help", "messageId": "a3"},
            headers=_auth(),
        )
        assert stranger.status_code == 200
        assert stranger.json()["reply"] == ""
        assert stranger.json()["decision"] == "blocked_not_allowlisted"

        chat = client.post(
            "/api/whatsapp/inbound",
            json={"from": OWNER_JID, "chatId": OWNER_JID, "text": "hello", "messageId": "a4"},
            headers=_auth(),
        )
        assert chat.status_code == 200
        assert chat.json()["reply"] == "model reply over whatsapp"

        refused = client.post(
            "/api/whatsapp/inbound",
            json={
                "from": OWNER_JID, "chatId": OWNER_JID,
                "text": "/run plugin_forge.create {}", "messageId": "a5",
            },
            headers=_auth(),
        )
        assert refused.status_code == 200
        assert refused.json()["reply"].startswith("Refused:")

        minted = client.post(
            "/api/whatsapp/inbound",
            json={
                "from": OWNER_JID, "chatId": OWNER_JID,
                "text": '/run system.notify {"message": "hi"}', "messageId": "a6",
            },
            headers=_auth(),
        )
        assert minted.status_code == 200
        code_match = CODE_RE.search(minted.json()["reply"])
        assert code_match, minted.json()["reply"]
        assert minted.json()["decision"] == "approval_required"

        confirmed = client.post(
            "/api/whatsapp/inbound",
            json={
                "from": OWNER_JID, "chatId": OWNER_JID,
                "text": f"YES {code_match.group(1)}", "messageId": "a7",
            },
            headers=_auth(),
        )
        assert confirmed.status_code == 200
        assert "notified" in confirmed.json()["reply"]
        assert confirmed.json()["decision"] == "approval_consumed"
        approved = [c for c in runner.calls if c[1].get("approved") is True]
        assert len(approved) == 1

        # Fail-closed token: with no token configured the gateway gate opens
        # (loopback default) but the plugin itself refuses inbound messages.
        monkeypatch.delenv("JARVIS_GATEWAY_TOKEN", raising=False)
        monkeypatch.setitem(gw_state._state, "settings", {})
        refused_no_token = client.post(
            "/api/whatsapp/inbound",
            json={"from": OWNER_JID, "chatId": OWNER_JID, "text": "/help", "messageId": "a8"},
        )
        assert refused_no_token.status_code == 200
        assert refused_no_token.json()["decision"] == "gateway_token_not_configured"
        assert "no gateway token" in refused_no_token.json()["reply"]
    finally:
        ctx.models = originals["models"]
        ctx.memory = originals["memory"]
        ctx.tool_runner = originals["tool_runner"]
        ctx.tool_resolver = originals["tool_resolver"]
        ctx.settings.pop("whatsapp", None)


def test_whatsapp_inbound_rejects_malformed_body(client, monkeypatch):
    monkeypatch.setenv("JARVIS_GATEWAY_TOKEN", TOKEN)
    monkeypatch.delenv("JARVIS__GATEWAY__AUTH_TOKEN", raising=False)
    response = client.post(
        "/api/whatsapp/inbound", json={"from": 12345, "text": "hi"}, headers=_auth()
    )
    assert response.status_code == 422


def test_whatsapp_inbound_503_when_registry_missing(client, monkeypatch):
    monkeypatch.setenv("JARVIS_GATEWAY_TOKEN", TOKEN)
    monkeypatch.delenv("JARVIS__GATEWAY__AUTH_TOKEN", raising=False)
    monkeypatch.setitem(gw_state._state, "plugin_registry", None)
    response = client.post(
        "/api/whatsapp/inbound",
        json={"from": OWNER_JID, "chatId": OWNER_JID, "text": "/help", "messageId": "b1"},
        headers=_auth(),
    )
    assert response.status_code == 503
    assert response.json()["detail"] == "WhatsApp bridge plugin not available"


def test_whatsapp_status_and_chats_routes(client, monkeypatch):
    monkeypatch.setenv("JARVIS_GATEWAY_TOKEN", TOKEN)
    monkeypatch.delenv("JARVIS__GATEWAY__AUTH_TOKEN", raising=False)

    unauth = client.get("/api/whatsapp/status")
    assert unauth.status_code == 401

    reg = gw_state.get_plugin_registry()
    assert reg is not None
    status_res = client.get("/api/whatsapp/status", headers=_auth())
    assert status_res.status_code == 200
    assert "enabled" in status_res.json()

    chats_res = client.get("/api/whatsapp/chats?limit=5", headers=_auth())
    assert chats_res.status_code == 200
    body = chats_res.json()
    assert "items" in body and isinstance(body["items"], list)

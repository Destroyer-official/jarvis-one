"""Unit tests for automatic async delegation in /api/agent/run and /api/whatsapp/inbound."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from jarvis_one.gateway import routes
from jarvis_one.platform.events import EventBus
from jarvis_one.platform.goal_queue import DurableGoalQueue
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.plugins.whatsapp_bridge.plugin import WhatsAppBridgePlugin

TOKEN = "test-gateway-token-1234567890abcdef"
OWNER = "447911123456"
OWNER_JID = f"{OWNER}@s.whatsapp.net"
STRANGER_JID = "447000000000@s.whatsapp.net"


class FakeRegistry:
    def __init__(self, wa_plugin: WhatsAppBridgePlugin | None = None) -> None:
        self.plugins: dict[str, Any] = {}
        if wa_plugin is not None:
            self.plugins["whatsapp_bridge"] = wa_plugin


def _make_wa_plugin(tmp_path: Path, *, enabled: bool = True) -> WhatsAppBridgePlugin:
    plugin = WhatsAppBridgePlugin()
    asyncio.run(
        plugin.setup(
            PluginContext(
                settings={
                    "whatsapp": {
                        "enabled": enabled,
                        "allow_from": [OWNER],
                        "self_number": OWNER,
                        "audit_log": str(tmp_path / "whatsapp_audit.jsonl"),
                    }
                },
                events=EventBus(),
            )
        )
    )
    return plugin


def test_whatsapp_inbound_auto_async_delegates_heavy_allowlisted_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("JARVIS_GATEWAY_TOKEN", TOKEN)
    wa_plugin = _make_wa_plugin(tmp_path)
    gq = DurableGoalQueue(db_path=tmp_path / "goals.sqlite")
    state_dict = {"goal_queue": gq}
    tool_calls: list[dict[str, Any]] = []

    async def fake_handler(**kwargs: Any) -> dict[str, Any]:
        tool_calls.append(dict(kwargs))
        return {"reply": "sync-reply", "decision": "chat"}

    async def fake_get_tool(name: str) -> Any:
        assert name == "whatsapp.inbound"
        return SimpleNamespace(handler=fake_handler)

    monkeypatch.setattr(routes, "_state", state_dict)
    monkeypatch.setattr(routes, "_get_plugin_tool", fake_get_tool)
    monkeypatch.setattr(routes, "get_plugin_registry", lambda: FakeRegistry(wa_plugin))

    heavy_text = "Please run a deep research report and full audit across all modules in the repository"
    req = routes.WhatsAppInboundRequest(
        **{"from": OWNER_JID, "chatId": OWNER_JID, "text": heavy_text, "messageId": "m-async-1"}
    )
    res = asyncio.run(routes.whatsapp_inbound(req))

    assert res["decision"] == "async_delegated"
    assert res["async_delegated"] is True
    assert res["allowed"] is True
    assert res["notify_channel"] == "whatsapp"
    assert res["notify_target"] == OWNER_JID
    assert res["goal_id"]
    assert res["reply"] == (
        f"Working on it — queued background task {res['goal_id']}. "
        "I'll message you here as soon as it finishes."
    )
    assert tool_calls == []

    queued = gq.claim_next()
    assert queued is not None
    assert queued["goal_id"] == res["goal_id"]
    assert queued["goal"] == heavy_text
    assert queued["notify_channel"] == "whatsapp"
    assert queued["notify_target"] == OWNER_JID


def test_whatsapp_inbound_skips_async_for_greeting_confirmation_stranger_and_no_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("JARVIS_GATEWAY_TOKEN", TOKEN)
    wa_plugin = _make_wa_plugin(tmp_path)
    gq = DurableGoalQueue(db_path=tmp_path / "goals.sqlite")
    state_dict = {"goal_queue": gq}
    tool_calls: list[dict[str, Any]] = []

    async def fake_handler(**kwargs: Any) -> dict[str, Any]:
        tool_calls.append(dict(kwargs))
        return {"reply": "handled-by-plugin", "decision": "plugin"}

    async def fake_get_tool(name: str) -> Any:
        return SimpleNamespace(handler=fake_handler)

    monkeypatch.setattr(routes, "_state", state_dict)
    monkeypatch.setattr(routes, "_get_plugin_tool", fake_get_tool)
    monkeypatch.setattr(routes, "get_plugin_registry", lambda: FakeRegistry(wa_plugin))

    heavy_text = "Please run a deep research report and full audit across all modules in the repository"

    # 1. Short greeting stays sync.
    res1 = asyncio.run(
        routes.whatsapp_inbound(
            routes.WhatsAppInboundRequest(**{"from": OWNER_JID, "chatId": OWNER_JID, "text": "hello", "messageId": "s1"})
        )
    )
    assert res1["decision"] == "plugin"

    # 2. Confirmation phrase stays in plugin (never queued as background goal).
    res2 = asyncio.run(
        routes.whatsapp_inbound(
            routes.WhatsAppInboundRequest(
                **{"from": OWNER_JID, "chatId": OWNER_JID, "text": "YES ABCD1234", "messageId": "s2"}
            )
        )
    )
    assert res2["decision"] == "plugin"

    # 3. Non-allowlisted stranger never queues a background goal.
    res3 = asyncio.run(
        routes.whatsapp_inbound(
            routes.WhatsAppInboundRequest(
                **{"from": STRANGER_JID, "chatId": STRANGER_JID, "text": heavy_text, "messageId": "s3"}
            )
        )
    )
    assert res3["decision"] == "plugin"

    # 4. Forwarded heavy text stays in plugin chat quarantine.
    res4 = asyncio.run(
        routes.whatsapp_inbound(
            routes.WhatsAppInboundRequest(
                **{"from": OWNER_JID, "chatId": OWNER_JID, "text": heavy_text, "messageId": "s4", "forwarded": True}
            )
        )
    )
    assert res4["decision"] == "plugin"

    # 5. Missing gateway token fails closed into plugin handler.
    monkeypatch.delenv("JARVIS_GATEWAY_TOKEN", raising=False)
    monkeypatch.delenv("JARVIS__GATEWAY__AUTH_TOKEN", raising=False)
    res5 = asyncio.run(
        routes.whatsapp_inbound(
            routes.WhatsAppInboundRequest(
                **{"from": OWNER_JID, "chatId": OWNER_JID, "text": heavy_text, "messageId": "s5"}
            )
        )
    )
    assert res5["decision"] == "plugin"

    assert len(tool_calls) == 5
    assert gq.claim_next() is None


def test_agent_run_respects_auto_async_delegate_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import jarvis_one.gateway.app as gw_app

    gq = DurableGoalQueue(db_path=tmp_path / "agent_goals.sqlite")
    monkeypatch.setitem(gw_app._state, "goal_queue", gq)

    sync_calls: list[str] = []

    class FakeRun:
        def to_dict(self) -> dict[str, Any]:
            return {"status": "completed", "run_id": "r-sync", "session_id": "s1"}

    class FakeOrchestrator:
        async def run(self, prompt: str, **kwargs: Any) -> FakeRun:
            sync_calls.append(prompt)
            return FakeRun()

    async def fake_broadcast(session_id: str, payload: dict[str, Any]) -> None:
        return None

    monkeypatch.setattr(routes, "get_orchestrator", lambda: FakeOrchestrator())
    monkeypatch.setattr(routes.manager, "broadcast", fake_broadcast)

    heavy_prompt = "Run a deep research report and full audit across all modules in the repo"

    # Env OFF (default): runs synchronously.
    monkeypatch.delenv("JARVIS_AUTO_ASYNC_DELEGATE", raising=False)
    req_default = routes.AgentRunRequest(prompt=heavy_prompt, session_id="s1")
    res_sync = asyncio.run(routes.agent_run(req_default, request=SimpleNamespace(is_disconnected=lambda: False)))
    assert res_sync["status"] == "completed"
    assert len(sync_calls) == 1

    # Env ON + async_delegate=False: explicit False still runs synchronously.
    monkeypatch.setenv("JARVIS_AUTO_ASYNC_DELEGATE", "1")
    req_opt_out = routes.AgentRunRequest(prompt=heavy_prompt, session_id="s1", async_delegate=False)
    res_opt_out = asyncio.run(routes.agent_run(req_opt_out, request=SimpleNamespace(is_disconnected=lambda: False)))
    assert res_opt_out["status"] == "completed"
    assert len(sync_calls) == 2

    # Env ON + async_delegate=None: auto-delegates to GoalQueue.
    req_auto = routes.AgentRunRequest(prompt=heavy_prompt, session_id="s1")
    res_queued = asyncio.run(routes.agent_run(req_auto, request=SimpleNamespace(is_disconnected=lambda: False)))
    assert res_queued["status"] == "queued"
    assert res_queued["async_delegated"] is True
    assert res_queued["goal_id"]
    assert len(sync_calls) == 2

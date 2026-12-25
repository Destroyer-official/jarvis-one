"""Unit tests for async WhatsApp WorklistOrchestrator grace timer & /send push-back."""

from __future__ import annotations

import asyncio
import json
import re
from types import SimpleNamespace

import httpx
import pytest

from jarvis_one.gateway import state as gw_state
from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.plugins.whatsapp_bridge.plugin import WhatsAppBridgePlugin

OWNER = "447911123456"
OWNER_JID = f"{OWNER}@s.whatsapp.net"
STRANGER_JID = "447000000000@s.whatsapp.net"
BRIDGE_TOKEN = "bridge-secret-token-xyz"
CODE_RE = re.compile(r"\b([0-9A-HJKMNP-TV-Z]{8})\b")


@pytest.fixture(autouse=True)
def _gateway_token(monkeypatch):
    monkeypatch.setenv("JARVIS_GATEWAY_TOKEN", "test-gateway-token-1234567890")
    monkeypatch.setenv("JARVIS__GATEWAY__AUTH_TOKEN", "test-gateway-token-1234567890")
    monkeypatch.setitem(gw_state._state, "settings", {})
    yield


class FakeModels:
    __jarvis_router__ = True

    async def chat(self, messages, system=None, **kwargs):
        return {"content": "chat fallback reply"}


class _FakeRun:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)

    def to_dict(self):
        return dict(self.__dict__)


class FakeOrchestrator:
    def __init__(self, *, delay: float = 0.0, run_result=None, approve_result=None):
        self.delay = delay
        self.run_result = run_result
        self.approve_result = approve_result
        self.run_calls = []
        self.approve_calls = []

    async def run(self, goal, **kwargs):
        self.run_calls.append((goal, kwargs))
        if self.delay > 0:
            await asyncio.sleep(self.delay)
        if callable(self.run_result):
            return self.run_result(goal, kwargs)
        return self.run_result or _FakeRun(
            run_id="run-1",
            goal=goal,
            intent="action",
            available=True,
            status="completed",
            final_answer="Finished checking disk space.",
            goal_summary="Disk check",
            steps=[{"id": 1, "status": "done", "title": "Check disk", "tool": "system.info"}],
            pending_step=None,
        )

    async def approve(self, run_id, approved=True, **kwargs):
        self.approve_calls.append((run_id, approved, kwargs))
        return self.approve_result or _FakeRun(
            run_id=run_id,
            goal="delete file",
            intent="action",
            available=True,
            status="completed",
            final_answer="Deleted Desktop/old.txt.",
            goal_summary="Delete",
            steps=[{"id": 1, "status": "done", "title": "Delete file", "tool": "system.file_trash"}],
            pending_step=None,
        )


def _capture_transport(sent_requests: list[dict]):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/send" and request.method == "POST":
            sent_requests.append(
                {
                    "url": str(request.url),
                    "auth": request.headers.get("Authorization"),
                    "body": json.loads(request.content.decode("utf-8")),
                }
            )
            return httpx.Response(200, json={"ok": True, "id": "wa-msg-1"})
        return httpx.Response(404, json={"error": "not found"})

    return httpx.MockTransport(handler)


def _make_plugin(
    tmp_path,
    *,
    orch: FakeOrchestrator,
    sent_requests: list[dict],
    async_grace_seconds: float = 4.0,
    auto_agent: bool = True,
    require_approval: bool = True,
) -> WhatsAppBridgePlugin:
    plugin = WhatsAppBridgePlugin()
    ctx = PluginContext(
        settings={
            "whatsapp": {
                "enabled": True,
                "bridge_url": "http://127.0.0.1:18082",
                "bridge_token": BRIDGE_TOKEN,
                "allow_from": [OWNER],
                "require_approval": require_approval,
                "auto_agent": auto_agent,
                "async_grace_seconds": async_grace_seconds,
                "audit_log": str(tmp_path / "logs" / "whatsapp_audit.jsonl"),
                "history_log": str(tmp_path / "logs" / "whatsapp_history.jsonl"),
            }
        },
        events=EventBus(),
        models=FakeModels(),
    )
    asyncio.run(plugin.setup(ctx))
    plugin.transport = _capture_transport(sent_requests)
    plugin._local_orchestrator = orch
    return plugin


def test_fast_worklist_task_replies_directly_within_grace_timer(tmp_path):
    sent: list[dict] = []
    orch = FakeOrchestrator(delay=0.01)
    plugin = _make_plugin(tmp_path, orch=orch, sent_requests=sent, async_grace_seconds=0.5)

    res = asyncio.run(
        plugin._tool_inbound(
            sender=OWNER_JID,
            chat_id=OWNER_JID,
            text="/do check disk space",
            message_id="fast-1",
        )
    )
    assert res["decision"] == "do_executed"
    assert "Finished checking disk space." in res["reply"]
    assert sent == []
    assert len(orch.run_calls) == 1


def test_slow_worklist_task_returns_working_ack_and_pushes_result_via_send(tmp_path):
    sent: list[dict] = []
    orch = FakeOrchestrator(delay=0.12)
    plugin = _make_plugin(tmp_path, orch=orch, sent_requests=sent, async_grace_seconds=0.03)

    async def scenario():
        res = await plugin._tool_inbound(
            sender=OWNER_JID,
            chat_id=OWNER_JID,
            text="check disk space",
            message_id="slow-1",
        )
        assert res["reply"] == "Working on it..."
        assert res["decision"] == "do_accepted_async"
        assert res["allowed"] is True
        assert sent == []

        assert len(plugin._background_tasks) == 1
        await asyncio.gather(*list(plugin._background_tasks))

    asyncio.run(scenario())

    assert len(sent) == 1
    assert sent[0]["url"] == "http://127.0.0.1:18082/send"
    assert sent[0]["auth"] == f"Bearer {BRIDGE_TOKEN}"
    assert sent[0]["body"]["to"] == OWNER_JID
    assert "Finished checking disk space." in sent[0]["body"]["text"]


def test_slow_worklist_pushback_preserves_yes_code_confirmation_flow(tmp_path):
    sent: list[dict] = []
    awaiting_run = _FakeRun(
        run_id="run-del-1",
        goal="delete Desktop/old.txt",
        intent="action",
        available=True,
        status="awaiting_approval",
        final_answer="",
        goal_summary="Delete file",
        steps=[{"id": 1, "status": "pending", "title": "Delete file", "tool": "system.file_trash"}],
        pending_step={
            "tool": "system.file_trash",
            "title": "Delete file",
            "safety": "dangerous",
            "arguments": {"path": "Desktop/old.txt"},
        },
    )
    orch = FakeOrchestrator(delay=0.12, run_result=awaiting_run)
    plugin = _make_plugin(
        tmp_path,
        orch=orch,
        sent_requests=sent,
        async_grace_seconds=0.03,
        require_approval=True,
    )

    async def scenario():
        ack = await plugin._tool_inbound(
            sender=OWNER_JID,
            chat_id=OWNER_JID,
            text="/do delete Desktop/old.txt",
            message_id="del-async-1",
        )
        assert ack["reply"] == "Working on it..."
        assert ack["decision"] == "do_accepted_async"

        await asyncio.gather(*list(plugin._background_tasks))
        assert len(sent) == 1
        pushed_text = sent[0]["body"]["text"]
        assert "YES " in pushed_text
        match = CODE_RE.search(pushed_text)
        assert match, f"Expected YES <code> in pushed text: {pushed_text!r}"
        code = match.group(1)

        confirm = await plugin._tool_inbound(
            sender=OWNER_JID,
            chat_id=OWNER_JID,
            text=f"YES {code}",
            message_id="del-async-2",
        )
        return confirm

    confirm_res = asyncio.run(scenario())
    assert confirm_res["decision"] == "approval_consumed"
    assert "Deleted Desktop/old.txt." in confirm_res["reply"]
    assert len(orch.approve_calls) == 1
    assert orch.approve_calls[0][0] == "run-del-1"
    assert orch.approve_calls[0][1] is True


def test_duplicate_message_id_guard_prevents_replay_of_async_worklist_task(tmp_path):
    sent: list[dict] = []
    orch = FakeOrchestrator(delay=0.12)
    plugin = _make_plugin(tmp_path, orch=orch, sent_requests=sent, async_grace_seconds=0.03)

    async def scenario():
        first = await plugin._tool_inbound(
            sender=OWNER_JID,
            chat_id=OWNER_JID,
            text="/do check disk space",
            message_id="dup-async-1",
        )
        assert first["reply"] == "Working on it..."
        assert first["decision"] == "do_accepted_async"

        # Immediate replay while background task is still running
        replay_inflight = await plugin._tool_inbound(
            sender=OWNER_JID,
            chat_id=OWNER_JID,
            text="/do check disk space",
            message_id="dup-async-1",
        )
        assert replay_inflight["decision"] == "duplicate"
        assert replay_inflight["reply"] == ""
        assert replay_inflight["allowed"] is False

        await asyncio.gather(*list(plugin._background_tasks))

        # Replay after background task completed
        replay_after = await plugin._tool_inbound(
            sender=OWNER_JID,
            chat_id=OWNER_JID,
            text="/do check disk space",
            message_id="dup-async-1",
        )
        assert replay_after["decision"] == "duplicate"
        assert replay_after["reply"] == ""
        assert replay_after["allowed"] is False

    asyncio.run(scenario())
    assert len(orch.run_calls) == 1
    assert len(sent) == 1


def test_allowlist_and_gateway_token_remain_fail_closed(tmp_path, monkeypatch):
    sent: list[dict] = []
    orch = FakeOrchestrator(delay=0.0)
    plugin = _make_plugin(tmp_path, orch=orch, sent_requests=sent, async_grace_seconds=0.03)

    stranger = asyncio.run(
        plugin._tool_inbound(
            sender=STRANGER_JID,
            chat_id=STRANGER_JID,
            text="/do check disk space",
            message_id="sec-1",
        )
    )
    assert stranger["decision"] == "blocked_not_allowlisted"
    assert stranger["reply"] == ""
    assert stranger["allowed"] is False

    monkeypatch.delenv("JARVIS_GATEWAY_TOKEN", raising=False)
    monkeypatch.delenv("JARVIS__GATEWAY__AUTH_TOKEN", raising=False)
    monkeypatch.setitem(gw_state._state, "settings", {})
    no_token = asyncio.run(
        plugin._tool_inbound(
            sender=OWNER_JID,
            chat_id=OWNER_JID,
            text="/do check disk space",
            message_id="sec-2",
        )
    )
    assert no_token["decision"] == "gateway_token_not_configured"
    assert no_token["allowed"] is False
    assert orch.run_calls == []
    assert sent == []

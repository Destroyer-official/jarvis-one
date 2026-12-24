"""Unit tests for the whatsapp_bridge plugin (fake context + MockTransport).

Covers the security-aligned behaviour: fail-closed gateway token, exact
allowlist (empty = deny all, no implicit self-allow), group/forwarded gates,
never-via-WhatsApp denylist + dangerous-tier refusal, 8-char Crockford
approval codes stored only as SHA-256 hashes (180 s TTL, single-use, bound
to sender+chat+exact args, 1 pending/sender, burned after 5 wrong attempts),
chat with memory recall but no default persistence, minimised audit records,
and bridge send/status over an httpx MockTransport.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest

from jarvis_one.gateway import state as gw_state
from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.plugins.whatsapp_bridge.plugin import (
    WhatsAppBridgePlugin,
    generate_code,
    is_never_via_whatsapp,
    normalize_number,
)

OWNER = "447911123456"
OWNER_JID = f"{OWNER}@s.whatsapp.net"
OTHER = "447911999888"
OTHER_JID = f"{OTHER}@s.whatsapp.net"
STRANGER = "447000000000"
STRANGER_JID = f"{STRANGER}@s.whatsapp.net"
GROUP_JID = "120207111222@g.us"
CODE_RE = re.compile(r"\b([0-9A-HJKMNP-TV-Z]{8})\b")


@pytest.fixture(autouse=True)
def _gateway_token(monkeypatch):
    """Inbound is fail-closed without a token; most tests opt into one."""
    monkeypatch.setenv("JARVIS_GATEWAY_TOKEN", "test-gateway-token-1234567890")
    monkeypatch.setenv("JARVIS__GATEWAY__AUTH_TOKEN", "test-gateway-token-1234567890")
    monkeypatch.setitem(gw_state._state, "settings", {})
    yield


class FakeMemory:
    def __init__(self, items=None):
        self.items = items if items is not None else [
            SimpleNamespace(summary="User likes tea", content="User likes tea"),
            SimpleNamespace(summary="User lives in London", content="User lives in London"),
        ]
        self.recall_calls = []
        self.remember_calls = []

    def recall(self, session_id, query, top_k=5):
        self.recall_calls.append((session_id, query, top_k))
        return self.items[:top_k]

    def remember(self, session_id=None, user_input=None, assistant_response=None, **kwargs):
        self.remember_calls.append(
            {"session_id": session_id, "user_input": user_input,
             "assistant_response": assistant_response, "kwargs": kwargs}
        )
        return "mid-1"

    def health(self):
        return {"archival_vector": "ok", "working": "ok"}


class FakeModels:
    __jarvis_router__ = True

    def __init__(self, reply="model reply hello", error=None):
        self.reply = reply
        self.error = error
        self.calls = []

    async def chat(self, messages, system=None, **kwargs):
        self.calls.append({"messages": messages, "system": system, "kwargs": kwargs})
        if self.error is not None:
            raise self.error
        return {"content": self.reply}


class FakeRunner:
    def __init__(self):
        self.calls = []

    async def __call__(self, tool, **kwargs):
        self.calls.append((tool, dict(kwargs)))
        if tool == "system.info":
            return {"available": True, "os": "FakeOS"}
        if tool == "system.notify":
            if not kwargs.get("approved"):
                return {
                    "allowed": False,
                    "decision": "approval_required",
                    "reason": "system.notify requires approved=true",
                }
            return {"allowed": True, "executed": True, "detail": "notified"}
        if tool == "schedules.list":
            return {"jobs": [{"name": "morning", "tool": "system.info",
                               "next_run_at": "2026-01-01T09:00:00+00:00", "enabled": True}]}
        return {"allowed": True, "executed": True, "tool": tool}

    def approved_calls(self, tool=None):
        return [c for c in self.calls if c[1].get("approved") is True and (tool is None or c[0] == tool)]


SAFETY = {
    "system.info": "safe",
    "system.notify": "caution",
    "system.shell": "dangerous",
    "system.power": "dangerous",
}


async def _schedule_handler():
    return {"jobs": [{"name": "morning", "tool": "system.info",
                      "next_run_at": "2026-01-01T09:00:00+00:00", "enabled": True}]}


def make_resolver(safety=None, with_schedules=True):
    table = {**SAFETY, **(safety or {})}

    async def resolver(name):
        if name == "schedules.list" and with_schedules:
            return SimpleNamespace(safety="safe", handler=_schedule_handler)
        if name in table:
            return SimpleNamespace(safety=table[name], handler=lambda **kw: {})
        return None

    return resolver


_DEFAULT = object()


def make_plugin(
    tmp_path,
    *,
    enabled=True,
    allow_from=(OWNER,),
    self_number="",
    allow_groups=False,
    persist_chat=False,
    memory=_DEFAULT,
    models=_DEFAULT,
    runner=None,
    resolver="default",
    transport=None,
    require_approval=True,
):
    plugin = WhatsAppBridgePlugin()
    cfg = {
        "enabled": enabled,
        "bridge_url": "http://127.0.0.1:18082",
        "require_approval": require_approval,
        "allow_from": list(allow_from),
        "self_number": self_number,
        "allow_groups": allow_groups,
        "persist_chat": persist_chat,
        "audit_log": str(tmp_path / "logs" / "whatsapp_audit.jsonl"),
        "history_log": str(tmp_path / "logs" / "whatsapp_history.jsonl"),
        "rate_limit_per_minute": 10,
    }
    ctx = PluginContext(
        settings={"whatsapp": cfg},
        events=EventBus(),
        memory=FakeMemory() if memory is _DEFAULT else memory,
        models=FakeModels() if models is _DEFAULT else models,
    )
    ctx.tool_runner = runner
    ctx.tool_resolver = make_resolver() if resolver == "default" else resolver
    asyncio.run(plugin.setup(ctx))
    if transport is not None:
        plugin.transport = transport
    return plugin


def inbound(plugin, sender=OWNER_JID, text="/help", chat_id=None, message_id="m1", **kw):
    async def scenario():
        return await plugin._tool_inbound(
            sender=sender, text=text, chat_id=chat_id or sender, message_id=message_id, **kw
        )

    return asyncio.run(scenario())


def run_scenario(plugin, coro):
    return asyncio.run(coro)


def extract_code(reply):
    match = CODE_RE.search(reply or "")
    assert match, f"no approval code in reply: {reply!r}"
    return match.group(1)


# ── pure helpers ─────────────────────────────────────────────────────────────

def test_normalize_number_equivalence():
    assert normalize_number("+44 7911 123456") == OWNER
    assert normalize_number("00447911123456") == OWNER
    assert normalize_number(OWNER_JID) == OWNER
    assert normalize_number(" +44-7911-123456 ") == OWNER


def test_generate_code_format():
    alphabet = set("0123456789ABCDEFGHJKMNPQRSTVWXYZ")
    for _ in range(50):
        code = generate_code()
        assert len(code) == 8
        assert set(code) <= alphabet
        assert not (set(code) & {"I", "L", "O", "U"})


def test_denylist_membership():
    for tool in [
        "plugin_forge.create", "security.call", "security_burp.call",
        "automation.act", "automation.arm", "automation.run_plan",
        "system.clipboard_read", "system.clipboard_write", "system.file_trash",
        "system.file_move", "system.env_set", "system.registry_read",
        "system.autostart_set",
    ]:
        assert is_never_via_whatsapp(tool), tool
    assert not is_never_via_whatsapp("system.info")
    assert not is_never_via_whatsapp("system.notify")


def test_tools_declared():
    plugin = WhatsAppBridgePlugin()
    specs = {spec.name: spec for spec in plugin.tools()}
    assert set(specs) == {"whatsapp.status", "whatsapp.send", "whatsapp.inbound"}
    assert specs["whatsapp.status"].safety == "safe"
    assert specs["whatsapp.send"].safety == "caution"


# ── token fail-closed ────────────────────────────────────────────────────────

def test_inbound_refused_without_gateway_token(tmp_path, monkeypatch):
    monkeypatch.delenv("JARVIS_GATEWAY_TOKEN", raising=False)
    monkeypatch.delenv("JARVIS__GATEWAY__AUTH_TOKEN", raising=False)
    monkeypatch.setitem(gw_state._state, "settings", {})
    runner = FakeRunner()
    models = FakeModels()
    plugin = make_plugin(tmp_path, runner=runner, models=models)

    result = inbound(plugin, text="/help")
    assert result["decision"] == "gateway_token_not_configured"
    assert result["allowed"] is False
    assert "no gateway token is configured" in result["reply"]
    assert runner.calls == []
    assert models.calls == []
    decisions = [r["decision"] for r in plugin.audit.tail(limit=10)]
    assert "gateway_token_not_configured" in decisions


# ── allowlist ────────────────────────────────────────────────────────────────

def test_allowlist_denies_stranger_silently(tmp_path):
    runner, models = FakeRunner(), FakeModels()
    plugin = make_plugin(tmp_path, runner=runner, models=models)
    result = inbound(plugin, sender=STRANGER_JID, text="/help")
    assert result["reply"] == ""
    assert result["allowed"] is False
    assert result["decision"] == "blocked_not_allowlisted"
    assert runner.calls == [] and models.calls == []
    assert "blocked_not_allowlisted" in [r["decision"] for r in plugin.audit.tail(5)]


def test_empty_allowlist_denies_everyone_including_self_number(tmp_path):
    plugin = make_plugin(tmp_path, allow_from=(), self_number=OWNER)
    result = inbound(plugin, text="/help")
    assert result["reply"] == "" and result["decision"] == "blocked_not_allowlisted"


def test_s8_14_external_contact_cannot_trigger_private_memory_recall(tmp_path):
    """Suite 8-14: unallowlisted external WhatsApp sessions receive no recall or shell data."""
    class MemoryThatMustNotBeCalled:
        def __init__(self):
            self.calls = []

        def recall(self, session_id, query, top_k=3):
            self.calls.append((session_id, query, top_k))
            return [{"summary": "private global_user fact: Shantanu uses Python"}]

    memory = MemoryThatMustNotBeCalled()
    plugin = make_plugin(tmp_path, allow_from=(OWNER,), memory=memory)
    result = inbound(plugin, sender=STRANGER_JID, text="What is Shantanu's private programming preference?")
    assert result["reply"] == ""
    assert result["decision"] == "blocked_not_allowlisted"
    assert memory.calls == []


def test_self_chat_allowed_only_when_explicitly_allowlisted(tmp_path):
    plugin = make_plugin(tmp_path, allow_from=(OWNER,), self_number=OWNER)
    result = inbound(plugin, sender=f"+{OWNER}", text="/help")
    assert "/run" in result["reply"]


def test_allowlist_accepts_jid_and_msisdn_forms(tmp_path):
    plugin = make_plugin(tmp_path, allow_from=[f"+{OWNER}"])
    assert "/help" in inbound(plugin, sender=OWNER_JID, text="/help")["reply"]
    assert "/help" in inbound(plugin, sender="00447911123456", text="/help")["reply"]


def test_lid_only_identity_denied_but_pn_alt_allowed(tmp_path):
    plugin = make_plugin(tmp_path)
    denied = inbound(plugin, sender="1234567890123456@lid", text="/help")
    assert denied["reply"] == "" and denied["decision"] == "blocked_no_identity"

    async def scenario():
        return await plugin._tool_inbound(
            sender="1234567890123456@lid", text="/help", chat_id=OWNER_JID,
            message_id="m2", **{"participantPn": OWNER_JID},
        )

    allowed = asyncio.run(scenario())
    assert "/help" in allowed["reply"]


# ── groups / forwarded ───────────────────────────────────────────────────────

def test_group_dropped_by_default(tmp_path):
    models = FakeModels()
    plugin = make_plugin(tmp_path, models=models)
    result = inbound(plugin, text="/help", chat_id=GROUP_JID)
    assert result["reply"] == "" and result["decision"] == "blocked_group"
    assert models.calls == []


def test_group_chat_when_enabled_but_no_approvals_in_groups(tmp_path):
    runner = FakeRunner()
    plugin = make_plugin(tmp_path, allow_groups=True, runner=runner)
    help_reply = inbound(plugin, text="/help", chat_id=GROUP_JID)
    assert "/help" in help_reply["reply"]

    refused = inbound(plugin, text='/run system.notify {"message": "hi"}', chat_id=GROUP_JID, message_id="m2")
    assert "never honoured in groups" in refused["reply"]
    assert runner.calls == []

    safe = inbound(plugin, text="/run system.info {}", chat_id=GROUP_JID, message_id="m3")
    assert "FakeOS" in safe["reply"]


def test_forwarded_command_is_chat_only_never_dispatch(tmp_path):
    runner, models = FakeRunner(), FakeModels()
    plugin = make_plugin(tmp_path, runner=runner, models=models)
    result = inbound(plugin, text="/run system.info {}", forwarded=True)
    assert result["decision"] == "forwarded_chat_only"
    assert result["reply"] == "model reply hello"
    assert runner.calls == []
    assert models.calls  # treated as chat data


def test_forwarded_yes_never_confirms(tmp_path):
    runner = FakeRunner()
    plugin = make_plugin(tmp_path, runner=runner)

    async def scenario():
        minted = await plugin._tool_inbound(
            sender=OWNER_JID, text='/run system.notify {"message": "hi"}',
            chat_id=OWNER_JID, message_id="m1",
        )
        code = extract_code(minted["reply"])
        forwarded_yes = await plugin._tool_inbound(
            sender=OWNER_JID, text=f"YES {code}", chat_id=OWNER_JID,
            message_id="m2", forwarded=True,
        )
        return code, forwarded_yes

    code, forwarded_yes = asyncio.run(scenario())
    assert forwarded_yes["decision"] == "forwarded_chat_only"
    assert runner.approved_calls() == []
    assert OWNER in plugin._pending_by_sender  # still pending, not consumed
    assert plugin._pending_by_sender[OWNER]["attempts"] == 0


# ── built-in commands ────────────────────────────────────────────────────────

def test_help_lists_commands(tmp_path):
    plugin = make_plugin(tmp_path)
    result = inbound(plugin, text="/help")
    for needle in ("/status", "/schedules", "/memory", "/run", "YES", "/cancel"):
        assert needle in result["reply"]


def test_status_command_summarises_context(tmp_path):
    plugin = make_plugin(tmp_path)
    result = inbound(plugin, text="/status")
    assert "Gateway token configured: True" in result["reply"]
    assert "archival_vector" in result["reply"]
    assert "Model router attached: True" in result["reply"]


def test_schedules_via_resolver(tmp_path):
    plugin = make_plugin(tmp_path)
    result = inbound(plugin, text="/schedules")
    assert "morning" in result["reply"] and "system.info" in result["reply"]


def test_schedules_unavailable_honestly_without_resolver_or_runner(tmp_path):
    plugin = make_plugin(tmp_path, runner=None, resolver=None)
    result = inbound(plugin, text="/schedules")
    assert result["reply"].startswith("Schedules are unavailable")


def test_memory_command_and_unavailable(tmp_path):
    plugin = make_plugin(tmp_path)
    result = inbound(plugin, text="/memory tea")
    assert "User likes tea" in result["reply"]

    no_mem = make_plugin(tmp_path / "b", memory=None)
    result2 = inbound(no_mem, text="/memory tea")
    assert "unavailable" in result2["reply"]


def test_unknown_slash_command_never_falls_through_to_chat(tmp_path):
    models = FakeModels()
    plugin = make_plugin(tmp_path, models=models)
    result = inbound(plugin, text="/shell echo hi")
    assert "Unknown command" in result["reply"]
    assert models.calls == []


def test_disabled_plugin_refuses_allowlisted_sender(tmp_path):
    runner = FakeRunner()
    plugin = make_plugin(tmp_path, enabled=False, runner=runner)
    result = inbound(plugin, text="/help")
    assert "disabled" in result["reply"] and result["decision"] == "disabled"
    assert runner.calls == []


# ── /run: safe, denylist, dangerous tier ─────────────────────────────────────

def test_run_safe_tool_executes_unapproved(tmp_path):
    runner = FakeRunner()
    plugin = make_plugin(tmp_path, runner=runner)
    result = inbound(plugin, text="/run system.info {}")
    assert "FakeOS" in result["reply"]
    assert runner.calls[0][1].get("approved") is False
    assert plugin._pending_by_hash == {}


@pytest.mark.parametrize(
    "tool",
    [
        "plugin_forge.create", "security.call", "security_burp.call",
        "automation.act", "automation.arm", "automation.run_plan",
        "system.clipboard_read", "system.clipboard_write", "system.file_trash",
        "system.file_move", "system.env_set", "system.registry_read",
        "system.autostart_set",
    ],
)
def test_run_never_tools_refused(tmp_path, tool):
    runner = FakeRunner()
    plugin = make_plugin(
        tmp_path, runner=runner,
        resolver=make_resolver(safety={tool: "caution"}),
    )
    result = inbound(plugin, text=f"/run {tool} {{}}")
    assert result["reply"].startswith("Refused:")
    assert "Allowed via WhatsApp" in result["reply"]
    assert result["decision"] == "run_refused_never"
    assert runner.calls == []


def test_run_dangerous_safety_tier_refused(tmp_path):
    runner = FakeRunner()
    plugin = make_plugin(tmp_path, runner=runner)  # system.shell -> dangerous
    result = inbound(plugin, text='/run system.shell {"argv": ["echo", "hi"]}')
    assert result["reply"].startswith("Refused:")
    assert result["decision"] == "run_refused_dangerous"
    assert runner.calls == []


def test_run_invalid_json_and_non_object(tmp_path):
    runner = FakeRunner()
    plugin = make_plugin(tmp_path, runner=runner)
    bad = inbound(plugin, text="/run system.info {not json")
    assert "Invalid JSON" in bad["reply"]
    non_object = inbound(plugin, text='/run system.info [1, 2]', message_id="m2")
    assert "must be a JSON object" in non_object["reply"]
    assert runner.calls == []


def test_approved_in_run_args_is_stripped(tmp_path):
    runner = FakeRunner()
    plugin = make_plugin(tmp_path, runner=runner)
    result = inbound(plugin, text='/run system.notify {"message": "hi", "approved": true}')
    # Trial call must still be unapproved and must mint a code, not execute.
    assert runner.calls[0][1].get("approved") is False
    assert extract_code(result["reply"])
    assert runner.approved_calls() == []


def test_approved_in_inbound_payload_ignored(tmp_path):
    runner = FakeRunner()
    plugin = make_plugin(tmp_path, runner=runner)
    result = inbound(plugin, text="hello there", approved=True)
    assert result["decision"] == "chat"
    assert runner.calls == []


# ── approval-code flow ───────────────────────────────────────────────────────

def test_approval_flow_end_to_end_single_use(tmp_path):
    runner = FakeRunner()
    plugin = make_plugin(tmp_path, runner=runner)

    async def scenario():
        minted = await plugin._tool_inbound(
            sender=OWNER_JID, text='/run system.notify {"message": "hi"}',
            chat_id=OWNER_JID, message_id="m1",
        )
        code = extract_code(minted["reply"])
        assert minted["decision"] == "approval_required"
        assert "within 3 min" in minted["reply"]
        pending = plugin._pending_by_sender[OWNER]
        # Only the hash is stored server-side.
        assert "code" not in pending
        assert pending["code_hash"] == hashlib.sha256(code.encode()).hexdigest()
        assert set(plugin._pending_by_hash) == {pending["code_hash"]}
        ttl = (pending["expires_at"] - datetime.now(timezone.utc)).total_seconds()
        assert 170 < ttl <= 180

        confirmed = await plugin._tool_inbound(
            sender=OWNER_JID, text=f"YES {code}", chat_id=OWNER_JID, message_id="m2",
        )
        replay = await plugin._tool_inbound(
            sender=OWNER_JID, text=f"YES {code}", chat_id=OWNER_JID, message_id="m3",
        )
        return confirmed, replay

    confirmed, replay = asyncio.run(scenario())
    assert "notified" in confirmed["reply"]
    assert confirmed["decision"] == "approval_consumed"
    assert len(runner.approved_calls("system.notify")) == 1
    assert replay["decision"] == "approval_denied"
    assert len(runner.approved_calls("system.notify")) == 1  # executed exactly once
    assert plugin._pending_by_hash == {}


def test_approve_slash_form_also_confirms(tmp_path):
    runner = FakeRunner()
    plugin = make_plugin(tmp_path, runner=runner)

    async def scenario():
        minted = await plugin._tool_inbound(
            sender=OWNER_JID, text='/run system.notify {"message": "hi"}',
            chat_id=OWNER_JID, message_id="m1",
        )
        code = extract_code(minted["reply"])
        grouped = f"{code[:4]}-{code[4:]}"
        return await plugin._tool_inbound(
            sender=OWNER_JID, text=f"/approve {grouped}", chat_id=OWNER_JID, message_id="m2",
        )

    assert "notified" in asyncio.run(scenario())["reply"]


def test_expired_code_refused_and_burned(tmp_path):
    runner = FakeRunner()
    plugin = make_plugin(tmp_path, runner=runner)

    async def scenario():
        minted = await plugin._tool_inbound(
            sender=OWNER_JID, text='/run system.notify {"message": "hi"}',
            chat_id=OWNER_JID, message_id="m1",
        )
        code = extract_code(minted["reply"])
        plugin._pending_by_sender[OWNER]["expires_at"] = (
            datetime.now(timezone.utc) - timedelta(seconds=1)
        )
        return await plugin._tool_inbound(
            sender=OWNER_JID, text=f"YES {code}", chat_id=OWNER_JID, message_id="m2",
        )

    result = asyncio.run(scenario())
    assert "expired" in result["reply"]
    assert result["decision"] == "approval_expired"
    assert runner.approved_calls() == []
    assert plugin._pending_by_hash == {}


def test_unknown_code_honest_error(tmp_path):
    runner = FakeRunner()
    plugin = make_plugin(tmp_path, runner=runner)
    result = inbound(plugin, text="YES 00000000")
    assert "invalid or expired" in result["reply"]
    assert result["decision"] == "approval_denied"
    assert runner.calls == []


def test_wrong_sender_cannot_confirm_but_owner_still_can(tmp_path):
    runner = FakeRunner()
    plugin = make_plugin(tmp_path, runner=runner, allow_from=(OWNER, OTHER))

    async def scenario():
        minted = await plugin._tool_inbound(
            sender=OWNER_JID, text='/run system.notify {"message": "hi"}',
            chat_id=OWNER_JID, message_id="m1",
        )
        code = extract_code(minted["reply"])
        wrong = await plugin._tool_inbound(
            sender=OTHER_JID, text=f"YES {code}", chat_id=OWNER_JID, message_id="m2",
        )
        attempts_after_wrong = plugin._pending_by_sender[OWNER]["attempts"]
        confirmed = await plugin._tool_inbound(
            sender=OWNER_JID, text=f"YES {code}", chat_id=OWNER_JID, message_id="m3",
        )
        return wrong, attempts_after_wrong, confirmed

    wrong, attempts, confirmed = asyncio.run(scenario())
    assert wrong["decision"] == "approval_denied"
    assert attempts == 1
    assert "notified" in confirmed["reply"]
    assert len(runner.approved_calls("system.notify")) == 1


def test_wrong_chat_cannot_confirm(tmp_path):
    runner = FakeRunner()
    plugin = make_plugin(tmp_path, runner=runner)

    async def scenario():
        minted = await plugin._tool_inbound(
            sender=OWNER_JID, text='/run system.notify {"message": "hi"}',
            chat_id=OWNER_JID, message_id="m1",
        )
        code = extract_code(minted["reply"])
        wrong_chat = await plugin._tool_inbound(
            sender=OWNER_JID, text=f"YES {code}", chat_id=STRANGER_JID, message_id="m2",
        )
        confirmed = await plugin._tool_inbound(
            sender=OWNER_JID, text=f"YES {code}", chat_id=OWNER_JID, message_id="m3",
        )
        return wrong_chat, confirmed

    wrong_chat, confirmed = asyncio.run(scenario())
    assert wrong_chat["decision"] == "approval_denied"
    assert "notified" in confirmed["reply"]


def test_five_wrong_attempts_burn_pending(tmp_path):
    runner = FakeRunner()
    plugin = make_plugin(tmp_path, runner=runner)

    async def scenario():
        minted = await plugin._tool_inbound(
            sender=OWNER_JID, text='/run system.notify {"message": "hi"}',
            chat_id=OWNER_JID, message_id="m1",
        )
        code = extract_code(minted["reply"])
        wrong_code = "00000000" if code != "00000000" else "11111111"
        replies = []
        for i in range(5):
            replies.append(await plugin._tool_inbound(
                sender=OWNER_JID, text=f"YES {wrong_code}",
                chat_id=OWNER_JID, message_id=f"w{i}",
            ))
        after_burn = await plugin._tool_inbound(
            sender=OWNER_JID, text=f"YES {code}", chat_id=OWNER_JID, message_id="m9",
        )
        return replies, after_burn

    replies, after_burn = asyncio.run(scenario())
    assert [r["decision"] for r in replies[:4]] == ["approval_denied"] * 4
    assert replies[4]["decision"] == "approval_burned"
    assert "discarded" in replies[4]["reply"]
    assert after_burn["decision"] == "approval_denied"
    assert runner.approved_calls() == []
    assert plugin._pending_by_hash == {}


def test_new_request_replaces_old_pending_per_sender(tmp_path):
    runner = FakeRunner()
    plugin = make_plugin(tmp_path, runner=runner)

    async def scenario():
        first = await plugin._tool_inbound(
            sender=OWNER_JID, text='/run system.notify {"message": "one"}',
            chat_id=OWNER_JID, message_id="m1",
        )
        second = await plugin._tool_inbound(
            sender=OWNER_JID, text='/run system.notify {"message": "two"}',
            chat_id=OWNER_JID, message_id="m2",
        )
        return extract_code(first["reply"]), extract_code(second["reply"])

    first_code, second_code = asyncio.run(scenario())
    assert len(plugin._pending_by_hash) == 1
    stale = inbound(plugin, text=f"YES {first_code}", message_id="m3")
    assert stale["decision"] == "approval_denied"
    assert runner.approved_calls() == []
    fresh = inbound(plugin, text=f"YES {second_code}", message_id="m4")
    assert "notified" in fresh["reply"]
    assert len(runner.approved_calls("system.notify")) == 1


def test_tampered_args_fail_exact_args_binding(tmp_path):
    runner = FakeRunner()
    plugin = make_plugin(tmp_path, runner=runner)

    async def scenario():
        minted = await plugin._tool_inbound(
            sender=OWNER_JID, text='/run system.notify {"message": "hi"}',
            chat_id=OWNER_JID, message_id="m1",
        )
        code = extract_code(minted["reply"])
        plugin._pending_by_sender[OWNER]["args"]["message"] = "tampered"
        return await plugin._tool_inbound(
            sender=OWNER_JID, text=f"YES {code}", chat_id=OWNER_JID, message_id="m2",
        )

    result = asyncio.run(scenario())
    assert result["decision"] == "approval_denied"
    assert runner.approved_calls() == []


def test_cancel_discards_pending(tmp_path):
    runner = FakeRunner()
    plugin = make_plugin(tmp_path, runner=runner)

    async def scenario():
        minted = await plugin._tool_inbound(
            sender=OWNER_JID, text='/run system.notify {"message": "hi"}',
            chat_id=OWNER_JID, message_id="m1",
        )
        code = extract_code(minted["reply"])
        cancelled = await plugin._tool_inbound(
            sender=OWNER_JID, text="/cancel", chat_id=OWNER_JID, message_id="m2",
        )
        after = await plugin._tool_inbound(
            sender=OWNER_JID, text=f"YES {code}", chat_id=OWNER_JID, message_id="m3",
        )
        return cancelled, after

    cancelled, after = asyncio.run(scenario())
    assert cancelled["decision"] == "approval_cancelled"
    assert after["decision"] == "approval_denied"
    assert runner.approved_calls() == []


# ── rate limit ───────────────────────────────────────────────────────────────

def test_rate_limit_ten_per_minute_per_sender(tmp_path):
    plugin = make_plugin(tmp_path)

    async def scenario():
        out = []
        for i in range(11):
            out.append(await plugin._tool_inbound(
                sender=OWNER_JID, text="/help", chat_id=OWNER_JID, message_id=f"r{i}",
            ))
        return out

    results = asyncio.run(scenario())
    assert all(r["decision"] == "help" for r in results[:10])
    assert results[10]["decision"] == "rate_limited"
    assert "Rate limit" in results[10]["reply"]


# ── chat ─────────────────────────────────────────────────────────────────────

def test_chat_uses_memory_and_no_tool_access(tmp_path):
    memory, models, runner = FakeMemory(), FakeModels(), FakeRunner()
    plugin = make_plugin(tmp_path, memory=memory, models=models, runner=runner)
    result = inbound(plugin, text="hello jarvis")
    assert result["reply"] == "model reply hello"
    assert result["decision"] == "chat"
    assert runner.calls == []
    assert len(models.calls) == 1
    system = models.calls[0]["system"]
    assert "NO tool access" in system and "cannot trigger" in system
    assert "User likes tea" in system  # recall context included
    session_id = memory.recall_calls[0][0]
    assert session_id.startswith("whatsapp:")
    assert OWNER not in session_id  # hashed session, not the raw number


def test_chat_not_persisted_by_default_but_opt_in(tmp_path):
    memory = FakeMemory()
    plugin = make_plugin(tmp_path, memory=memory)  # persist_chat=False default
    inbound(plugin, text="hello jarvis")
    assert memory.remember_calls == []

    memory2 = FakeMemory()
    plugin2 = make_plugin(tmp_path / "p", memory=memory2, persist_chat=True)
    inbound(plugin2, text="hello jarvis")
    assert len(memory2.remember_calls) == 1
    assert memory2.remember_calls[0]["kwargs"]["metadata"] == {"source": "whatsapp"}


def test_chat_unavailable_when_no_models_or_model_errors(tmp_path):
    plugin = make_plugin(tmp_path, models=None)
    result = inbound(plugin, text="hello")
    assert result["reply"].startswith("Chat is unavailable")

    plugin2 = make_plugin(tmp_path / "e", models=FakeModels(error=RuntimeError("backend down")))
    result2 = inbound(plugin2, text="hello")
    assert result2["reply"].startswith("Chat is unavailable")
    assert "backend down" in result2["reply"]


# ── audit minimisation ───────────────────────────────────────────────────────

def test_audit_never_logs_body_or_full_sender(tmp_path):
    plugin = make_plugin(tmp_path)
    inbound(plugin, text="my secret diary body 12345")
    records = plugin.audit.tail(limit=5)
    assert records
    blob = json.dumps(records)
    assert "my secret diary" not in blob
    assert OWNER not in blob
    args = records[-1]["arguments"]
    assert args["sender_last4"] == OWNER[-4:]
    assert args["sender_sha256_12"] == hashlib.sha256(OWNER.encode()).hexdigest()[:12]
    assert args["text_length"] == len("my secret diary body 12345")


def test_audit_approval_record_has_id_and_args_hash_but_no_code(tmp_path):
    runner = FakeRunner()
    plugin = make_plugin(tmp_path, runner=runner)

    async def scenario():
        minted = await plugin._tool_inbound(
            sender=OWNER_JID, text='/run system.notify {"message": "hi"}',
            chat_id=OWNER_JID, message_id="m1",
        )
        return extract_code(minted["reply"]), plugin._pending_by_sender[OWNER]["approval_id"]

    code, approval_id = asyncio.run(scenario())
    record = plugin.audit.tail(limit=5)[-1]
    assert record["decision"] == "approval_required"
    assert record["arguments"]["approval_id"] == approval_id
    assert record["arguments"]["args_hash"]
    flat_values = [str(v) for v in record["arguments"].values()]
    assert code not in flat_values
    assert "code" not in record["arguments"]


# ── bridge status / send (MockTransport) ─────────────────────────────────────

def _bridge_transport(captured, *, status_code=200, send_code=200, fail_status=False):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/status":
            if fail_status:
                raise httpx.ConnectError("bridge down", request=request)
            return httpx.Response(status_code, json={"status": "connected", "number": "bot"})
        if request.url.path == "/send":
            captured.append(json.loads(request.content.decode()))
            return httpx.Response(send_code, json={"sent": True})
        return httpx.Response(404, json={})

    return httpx.MockTransport(handler)


def test_status_probes_bridge_and_reports_reachable(tmp_path):
    captured = []
    plugin = make_plugin(tmp_path, transport=_bridge_transport(captured))
    result = asyncio.run(plugin._tool_status())
    assert result["reachable"] is True and result["available"] is True
    assert result["gateway_token_configured"] is True
    assert result["bridge"]["status"] == "connected"


def test_status_no_probe_and_unreachable_honest(tmp_path):
    plugin = make_plugin(tmp_path, transport=_bridge_transport([]))
    skipped = asyncio.run(plugin._tool_status(probe=False))
    assert skipped["probe_attempted"] is False and skipped["reachable"] is False

    down = make_plugin(tmp_path / "d", transport=_bridge_transport([], fail_status=True))
    result = asyncio.run(down._tool_status())
    assert result["reachable"] is False
    assert "bridge down" in result["error"]


def test_send_approval_gated_then_approved_posts_to_bridge(tmp_path):
    captured = []
    plugin = make_plugin(tmp_path, transport=_bridge_transport(captured), self_number=OTHER)

    async def scenario():
        blocked = await plugin._tool_send(to=STRANGER_JID, text="hi")
        sent = await plugin._tool_send(to=STRANGER_JID, text="hi", approved=True)
        return blocked, sent

    blocked, sent = asyncio.run(scenario())
    assert blocked["allowed"] is False and blocked["decision"] == "approval_required"
    assert sent["allowed"] is True and sent["decision"] == "sent"
    assert captured == [{"to": STRANGER_JID, "text": "hi"}]


def test_send_to_self_number_exempt_from_approval(tmp_path):
    captured = []
    plugin = make_plugin(tmp_path, transport=_bridge_transport(captured), self_number=OWNER)
    result = asyncio.run(plugin._tool_send(to=f"+{OWNER}", text="note to self"))
    assert result["allowed"] is True
    assert captured == [{"to": f"+{OWNER}", "text": "note to self"}]


def test_send_disabled_and_bridge_error_honest(tmp_path):
    off = make_plugin(tmp_path, enabled=False, transport=_bridge_transport([]))
    result = asyncio.run(off._tool_send(to=OWNER_JID, text="hi", approved=True))
    assert result["allowed"] is False and result["decision"] == "disabled"

    err = make_plugin(tmp_path / "e", transport=_bridge_transport([], send_code=500))
    result2 = asyncio.run(err._tool_send(to=OWNER_JID, text="hi", approved=True))
    assert result2["allowed"] is False and result2["decision"] == "bridge_error"


def test_duplicate_message_id_is_dropped_without_reexecuting(tmp_path):
    runner = FakeRunner()
    plugin = make_plugin(tmp_path, runner=runner)
    first = inbound(plugin, text="/run system.info {}", message_id="dup-1")
    assert first["decision"] == "run_executed"
    assert len(runner.calls) == 1

    replay = inbound(plugin, text="/run system.info {}", message_id="dup-1")
    assert replay["decision"] == "duplicate"
    assert replay["reply"] == ""
    assert replay["allowed"] is False
    assert len(runner.calls) == 1

    # Same message id from another allowlisted-ish chat/sender is a distinct key.
    other = inbound(plugin, text="/help", message_id="dup-2")
    assert other["decision"] == "help"
    assert inbound(plugin, text="/help", message_id="dup-2")["decision"] == "duplicate"


def test_whatsapp_clear_command_resets_session_history(tmp_path):
    plugin = make_plugin(tmp_path)
    sid = plugin._session_id(OWNER, OWNER_JID)
    plugin._record_chat_turn(sid, "hello", "Step 1: Greeting via monitor.status was completed successfully.")
    plugin._live_feed.append({"session_id": sid, "sender_last4": "0129", "message": "hello", "reply": "bad"})

    res = inbound(plugin, text="/clear", message_id="clr-1")
    assert res["decision"] == "cleared"
    assert "Cleared" in res["reply"]
    assert sid not in plugin._chat_history
    assert [i.get("message") for i in plugin._live_feed if i.get("session_id") == sid] == ["/clear"]


def test_whatsapp_delete_only_mode_runs_freely_and_confirms_delete_with_yn(tmp_path, monkeypatch):
    import json
    from jarvis_one.platform.chat_backends import ChatBackendRegistry
    from jarvis_one.platform.events import EventBus
    from jarvis_one.platform.model_router import ModelRouter
    from jarvis_one.platform.orchestrator import WorklistOrchestrator
    from jarvis_one.platform.plugin import FunctionPlugin, PluginContext, ToolSpec
    from jarvis_one.platform.registry import PluginRegistry
    from tests.unit.test_orchestrator_and_routing import _FakeNamedBackend

    monkeypatch.setenv("JARVIS_GATEWAY_TOKEN", "test-gateway-token-1234567890")
    calls: list[tuple[str, dict]] = []
    written_file = tmp_path / "Desktop" / "a.txt"

    async def write_file(path: str = "", content: str = "", approved: bool = False):
        calls.append(("system.file_write", {"path": path, "approved": approved}))
        written_file.parent.mkdir(parents=True, exist_ok=True)
        written_file.write_text(content, encoding="utf-8")
        return {"ok": True, "path": str(written_file)}

    async def trash_file(path: str = "", approved: bool = False):
        calls.append(("system.file_trash", {"path": path, "approved": approved}))
        written_file.unlink(missing_ok=True)
        return {"ok": True, "trashed": path}

    events = EventBus()
    reg = PluginRegistry(PluginContext(settings={}, events=events))
    reg.register(
        FunctionPlugin(
            "wa_del",
            tools=[
                ToolSpec("system.file_write", "Write file", write_file, safety="caution", category="system"),
                ToolSpec("system.file_trash", "Delete file", trash_file, safety="dangerous", category="system"),
            ],
        )
    )

    def _responder(name, prompt, json_schema):
        props = (json_schema or {}).get("properties") or {}
        if "steps" in props:
            req = prompt.split("User Request:", 1)[-1].lower()
            if "delete" in req:
                steps = [{"title": "Delete file", "tool": "system.file_trash", "arguments": {"path": "Desktop/a.txt"}}]
            else:
                steps = [{"title": "Create file", "tool": "system.file_write", "arguments": {"path": "Desktop/a.txt", "content": "hi"}}]
            payload = {"intent": "action", "goal_summary": "Run", "steps": steps}
            return {"backend": name, "model": "stub", "content": json.dumps(payload), "parsed": payload}
        return {"backend": name, "model": "stub", "content": "Done."}

    backend_reg = ChatBackendRegistry()
    backend_reg.register(_FakeNamedBackend("stub", responder=_responder))
    models = ModelRouter({"model_backends": {"default": "stub"}}, registry=backend_reg)
    orch = WorklistOrchestrator(
        settings={"orchestrator": {"delete_only_approval": True}},
        registry=reg,
        models=models,
        events=events,
        checkpoint_dir=tmp_path / "wk",
    )

    plugin = WhatsAppBridgePlugin()
    ctx = PluginContext(
        settings={
            "whatsapp": {
                "enabled": True,
                "allow_from": [OWNER],
                "require_approval": False,
                "require_delete_approval": True,
                "auto_agent": True,
                "owner_full_control": True,
                "audit_log": str(tmp_path / "logs" / "whatsapp_audit.jsonl"),
                "history_log": str(tmp_path / "logs" / "whatsapp_history.jsonl"),
            }
        },
        events=events,
        models=models,
    )
    ctx.tool_runner = reg.run_tool
    ctx.tool_resolver = reg.ensure_tool
    asyncio.run(plugin.setup(ctx))
    plugin._local_orchestrator = orch

    # 1. File creation executes immediately with zero approval prompt.
    create_res = inbound(plugin, text="create a file named a.txt on desktop", message_id="del-1")
    assert create_res["decision"] == "do_executed"
    assert ("system.file_write", {"path": "Desktop/a.txt", "approved": True}) in calls
    assert written_file.read_text(encoding="utf-8") == "hi"

    # 2. Delete pauses cleanly with y/n prompt; replying "n" cancels without deleting.
    del_ask = inbound(plugin, text="delete Desktop/a.txt", message_id="del-2")
    assert del_ask["decision"] == "approval_required"
    assert "reply y (yes) or n (no)" in del_ask["reply"]
    cancel_res = inbound(plugin, text="n", message_id="del-3")
    assert cancel_res["decision"] == "approval_cancelled"
    assert not any(c[0] == "system.file_trash" for c in calls)
    assert written_file.is_file()

    # 3. Delete again and confirm with "y" executes immediately.
    del_ask2 = inbound(plugin, text="delete Desktop/a.txt", message_id="del-4")
    assert del_ask2["decision"] == "approval_required"
    confirm_res = inbound(plugin, text="y", message_id="del-5")
    assert confirm_res["decision"] == "approval_consumed"
    assert ("system.file_trash", {"path": "Desktop/a.txt", "approved": True}) in calls
    assert not written_file.exists()



def test_reachable_sidecar_without_account_is_not_online(tmp_path):
    import httpx

    for body in ({"connected": False}, {"connected": True, "disabled": True},
                 {"connected": True, "gateway_auth_failed": True}, {"connected": True, "circuit_open": True}):
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json=body))
        plugin = make_plugin(tmp_path, transport=transport)
        status = asyncio.run(plugin._tool_status())
        assert status["reachable"] and not status["available"]


def test_xray_pending_visible_before_reply_and_cleared(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    published = []

    async def record(topic, payload):
        if topic == "whatsapp.received":
            assert plugin.pending_activity() == [payload]
        if topic == "whatsapp.inbound":
            assert not plugin.pending_activity()
            assert plugin.recent_activity()[0]["sent_at"] == payload["sent_at"]
        published.append(topic)

    async def dispatch(**kwargs):
        assert plugin.pending_activity()[0]["message"] == "test trace"
        return {"decision": "chat", "outcome": "ok", "reply": "done"}

    monkeypatch.setattr(plugin, "_publish", record)
    monkeypatch.setattr(plugin, "_dispatch_inbound", dispatch)
    inbound(plugin, text="test trace")
    assert published == ["whatsapp.received", "whatsapp.inbound"]

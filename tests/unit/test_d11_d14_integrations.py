"""Integration tests for D11–D13 live plugin wiring (WhatsApp outbox, plugin forge, desktop ui_batch)."""

from __future__ import annotations

import asyncio

import httpx

from jarvis_one.platform import plugin_forge
from jarvis_one.platform.dynamic import CandidateTool, DurableOutbox, GapClass, OutboxState
from jarvis_one.plugins.automation_desktop.plugin import DesktopAutomationPlugin
from jarvis_one.plugins.whatsapp_bridge.plugin import WhatsAppBridgePlugin


def _make_wa(tmp_path, handler):
    p = WhatsAppBridgePlugin()
    p.enabled = True
    p.require_approval = False
    p.bridge_url = "http://bridge.local"
    p.outbox = DurableOutbox(tmp_path / "wa_outbox.sqlite")
    p.transport = httpx.MockTransport(handler)
    return p


def test_whatsapp_send_uses_outbox_dedups_and_handles_timeout_and_errors(tmp_path):
    calls = []

    def ok_handler(req: httpx.Request) -> httpx.Response:
        calls.append((req.headers.get("Idempotency-Key"), req.content))
        return httpx.Response(200, json={"ok": True, "id": "wa-123"})

    p = _make_wa(tmp_path, ok_handler)
    try:
        # First send hits bridge and stores accepted + provider_ref.
        r1 = asyncio.run(p._tool_send(to="+15550001", text="hello", idempotency_key="k-1", run_id="run-1"))
        assert r1["allowed"] is True and r1["decision"] == "sent"
        assert r1["delivery_state"] == OutboxState.ACCEPTED.value
        assert r1["provider_ref"] == "wa-123"
        assert len(calls) == 1
        assert calls[0][0] == "k-1"

        # Retry with same idempotency key does NOT hit bridge again!
        r2 = asyncio.run(p._tool_send(to="+15550001", text="hello", idempotency_key="k-1", run_id="run-1"))
        assert r2["allowed"] is True and r2["deduplicated"] is True
        assert r2["provider_ref"] == "wa-123"
        assert len(calls) == 1

        # Timeout marks UNKNOWN and blocks blind resend!
        t_calls = 0

        def timeout_handler(req: httpx.Request) -> httpx.Response:
            nonlocal t_calls
            t_calls += 1
            raise httpx.ReadTimeout("timed out after accept")

        p.transport = httpx.MockTransport(timeout_handler)
        r3 = asyncio.run(p._tool_send(to="+15550002", text="risky", idempotency_key="k-timeout", run_id="run-2"))
        assert r3["allowed"] is False and r3["decision"] == "unavailable"
        assert r3["delivery_state"] == OutboxState.UNKNOWN.value
        assert r3["reconcile_required"] is True
        assert t_calls == 1

        # Second attempt with same key stays blocked until reconciled!
        r4 = asyncio.run(p._tool_send(to="+15550002", text="risky", idempotency_key="k-timeout", run_id="run-2"))
        assert r4["decision"] == "reconcile_required"
        assert r4["delivery_state"] == OutboxState.UNKNOWN.value
        assert t_calls == 1

        # Pre-send ConnectError returns row to QUEUED (retryable).
        p.transport = httpx.MockTransport(lambda req: (_ for _ in ()).throw(httpx.ConnectError("refused")))
        r5 = asyncio.run(p._tool_send(to="+15550003", text="retry me", idempotency_key="k-conn"))
        assert r5["decision"] == "unavailable"
        assert r5["delivery_state"] == OutboxState.QUEUED.value

        # HTTP 400 -> FAILED, HTTP 503 -> UNKNOWN (preserving decision="bridge_error").
        p.transport = httpx.MockTransport(lambda req: httpx.Response(400, json={"error": "bad"}))
        r6 = asyncio.run(p._tool_send(to="+15550004", text="bad", idempotency_key="k-400"))
        assert r6["decision"] == "bridge_error" and r6["delivery_state"] == OutboxState.FAILED.value

        p.transport = httpx.MockTransport(lambda req: httpx.Response(503, json={"error": "down"}))
        r7 = asyncio.run(p._tool_send(to="+15550005", text="down", idempotency_key="k-503"))
        assert r7["decision"] == "bridge_error" and r7["delivery_state"] == OutboxState.UNKNOWN.value
    finally:
        p.outbox.close()


def test_plugin_forge_d13_protects_all_builtins_and_diagnoses_gaps():
    promo = plugin_forge.create_promotion_registry()
    for name in ("system_os", "whatsapp_bridge", "plugin_forge"):
        res = promo.evaluate_and_promote(
            CandidateTool(name, "9.9.9", ("system.read",), ("x",), "sha:test"),
            authorized_scopes=("system.read",),
            sandbox_validate=lambda c: (True, ""),
            oracle_test=lambda c: {"passed": 1, "failed": 0, "negative_passed": 1, "negative_failed": 0},
        )
        assert not res.ok and res.reason == "cannot_overwrite_protected_builtin"
    diag = plugin_forge.diagnose_capability_gap(evidence_type="foo", permission_denied=True)
    assert diag["gap_class"] == GapClass.PERMISSION_DENIED.value
    assert diag["can_generate_candidate"] is False


def test_desktop_plugin_declares_ui_batch_and_fails_closed():
    plugin = DesktopAutomationPlugin()
    names = {spec.name for spec in plugin.tools()}
    assert "automation.ui_batch" in names
    disabled = asyncio.run(plugin._tool_ui_batch([{"action": "focus", "control_id": "ok"}]))
    assert disabled["ok"] is False and disabled["decision"] == "disabled"
    plugin.enabled = True
    empty = asyncio.run(plugin._tool_ui_batch([]))
    assert empty["ok"] is False

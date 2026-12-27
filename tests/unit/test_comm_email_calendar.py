"""Unit tests for the comm_email_calendar plugin."""

from __future__ import annotations

import asyncio
import email
import io
import ssl
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import SAFETY_LEVELS, PluginContext
from jarvis_one.plugins.comm_email_calendar import Plugin as ExportedPlugin
from jarvis_one.plugins.comm_email_calendar.plugin import (
    CommEmailCalendarPlugin,
    _extract_calendar_data_from_multistatus,
    build_ics_event,
    parse_ics_events,
    sanitize_header_value,
    validate_email_address,
    validate_http_url,
)

ENV_KEYS = (
    "JARVIS_IMAP_HOST",
    "JARVIS_IMAP_PORT",
    "JARVIS_EMAIL_USER",
    "JARVIS_EMAIL_PASSWORD",
    "JARVIS_SMTP_HOST",
    "JARVIS_SMTP_PORT",
    "JARVIS_EMAIL_FROM",
    "JARVIS_CALDAV_URL",
    "JARVIS_CALDAV_USER",
    "JARVIS_CALDAV_PASSWORD",
    "JARVIS_CALENDAR_ICS_PATH",
    "JARVIS_COMM_TIMEOUT",
    "JARVIS_EMAIL_DRAFTS_DIR",
    "JARVIS_EMAIL_REQUIRE_CONFIRM",
)


def _clear_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def _make_plugin(settings: dict[str, Any] | None = None) -> CommEmailCalendarPlugin:
    plugin = CommEmailCalendarPlugin()
    asyncio.run(plugin.setup(PluginContext(settings={"comm_email_calendar": settings or {}}, events=EventBus())))
    return plugin


def _tool_map(plugin: CommEmailCalendarPlugin) -> dict[str, Any]:
    return {spec.name: spec for spec in plugin.tools()}


def test_plugin_export_and_tool_schemas(monkeypatch: pytest.MonkeyPatch):
    _clear_env(monkeypatch)
    assert ExportedPlugin is CommEmailCalendarPlugin
    plugin = _make_plugin()
    specs = list(plugin.tools())
    expected = {
        "email.status",
        "email.list_recent",
        "email.draft",
        "email.triage",
        "email.send",
        "calendar.list_events",
        "calendar.create_event",
    }
    names = [spec.name for spec in specs]
    assert set(names) == expected
    assert len(names) == len(set(names))
    for spec in specs:
        assert spec.safety in SAFETY_LEVELS
        assert isinstance(spec.parameters, dict)
        assert spec.parameters.get("type") == "object"


def test_honest_unavailable_when_env_missing(monkeypatch: pytest.MonkeyPatch):
    _clear_env(monkeypatch)
    plugin = _make_plugin()
    h = plugin.health()
    assert h["available"] is False
    assert "JARVIS_IMAP_HOST" in h["reason"]
    assert "JARVIS_CALDAV_URL" in h["reason"]
    assert h["imap"]["available"] is False
    assert h["smtp"]["available"] is False
    assert h["caldav"]["available"] is False
    assert h["ics"]["available"] is False

    tools = _tool_map(plugin)
    email_status = asyncio.run(tools["email.status"].handler())
    assert email_status["available"] is False
    assert "JARVIS_EMAIL_USER" in email_status["reason"]

    list_res = asyncio.run(tools["email.list_recent"].handler())
    assert list_res["available"] is False
    assert "JARVIS_IMAP_HOST" in list_res["missing"]

    send_res = asyncio.run(tools["email.send"].handler(to="a@example.com", subject="Hi", body="Hello"))
    assert send_res["available"] is False
    assert "JARVIS_SMTP_HOST" in send_res["missing"]

    cal_list = asyncio.run(tools["calendar.list_events"].handler())
    assert cal_list["available"] is False
    assert "JARVIS_CALDAV_URL" in cal_list["reason"]

    cal_create = asyncio.run(tools["calendar.create_event"].handler(summary="Test", dtstart="2026-05-01T10:00:00Z"))
    assert cal_create["available"] is False
    assert "JARVIS_CALDAV_URL" in cal_create["missing"]


def test_header_injection_and_url_guards(monkeypatch: pytest.MonkeyPatch):
    _clear_env(monkeypatch)
    with pytest.raises(ValueError, match="Header injection"):
        sanitize_header_value("Hello\r\nBcc: attacker@evil.com", field="subject")
    with pytest.raises(ValueError, match="Header injection"):
        validate_email_address("alice@example.com\nBcc: evil@example.com", field="to")
    with pytest.raises(ValueError, match="Invalid email"):
        validate_email_address("not-an-email", field="to")
    with pytest.raises(ValueError, match="Unsupported URL scheme"):
        validate_http_url("file:///etc/passwd")
    with pytest.raises(ValueError, match="Unsupported URL scheme"):
        validate_http_url("ftp://example.com/cal")

    monkeypatch.setenv("JARVIS_SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("JARVIS_EMAIL_USER", "bot@example.com")
    monkeypatch.setenv("JARVIS_EMAIL_PASSWORD", "super-secret")
    plugin = _make_plugin()
    tools = _tool_map(plugin)
    res = asyncio.run(
        tools["email.send"].handler(
            to="alice@example.com",
            subject="Hi\r\nBcc: evil@example.com",
            body="body",
        )
    )
    assert res["ok"] is False
    assert res["blocked"] is True
    assert "Header injection" in res["error"]


def test_ics_parse_generate_and_round_trip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _clear_env(monkeypatch)
    sample = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:ev-1@example.com\r\n"
        "DTSTART:20260601T090000Z\r\n"
        "DTEND:20260601T100000Z\r\n"
        "SUMMARY:Design\\, Review;\r\n"
        "DESCRIPTION:First line\\nSecond line\r\n"
        " wrapped continuation\r\n"
        "LOCATION:Room 42\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:ev-2@example.com\r\n"
        "DTSTART;VALUE=DATE:20260610\r\n"
        "SUMMARY:All-day summit\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    events = parse_ics_events(sample)
    assert len(events) == 2
    assert events[0]["summary"] == "Design, Review;"
    assert events[0]["description"] == "First line\nSecond linewrapped continuation"
    assert events[0]["all_day"] is False
    assert events[1]["dtstart"] == "2026-06-10"
    assert events[1]["all_day"] is True

    filtered = parse_ics_events(sample, start="2026-06-05T00:00:00Z")
    assert [e["uid"] for e in filtered] == ["ev-2@example.com"]

    uid, generated = build_ics_event(
        summary="Team Sync",
        dtstart="2026-07-15T14:30:00Z",
        dtend="2026-07-15T15:00:00Z",
        description="Agenda:\n1. Status",
        location="Online",
    )
    assert "BEGIN:VEVENT" in generated
    assert uid in generated

    plugin = _make_plugin()
    tools = _tool_map(plugin)
    out_file = tmp_path / "cal" / "meeting.ics"
    created = asyncio.run(
        tools["calendar.create_event"].handler(
            summary="Exported Event",
            dtstart="2026-08-01T12:00:00Z",
            location="HQ",
            export_ics_path=str(out_file),
        )
    )
    assert created["available"] is True
    assert created["ok"] is True
    assert created["mode"] == "ics_export"
    assert out_file.is_file()

    listed = asyncio.run(tools["calendar.list_events"].handler(ics_path=str(out_file)))
    assert listed["available"] is True
    assert listed["count"] == 1
    assert listed["events"][0]["summary"] == "Exported Event"
    assert listed["events"][0]["location"] == "HQ"


def test_imap_list_recent_mocked(monkeypatch: pytest.MonkeyPatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("JARVIS_IMAP_HOST", "imap.example.com")
    monkeypatch.setenv("JARVIS_IMAP_PORT", "993")
    monkeypatch.setenv("JARVIS_EMAIL_USER", "user@example.com")
    monkeypatch.setenv("JARVIS_EMAIL_PASSWORD", "top-secret-password")

    recorded: dict[str, Any] = {}

    class FakeIMAP:
        def __init__(self, host, port, ssl_context=None, timeout=None):
            recorded["host"] = host
            recorded["port"] = port
            recorded["ssl_context"] = ssl_context
            recorded["timeout"] = timeout

        def login(self, user, password):
            recorded["login"] = (user, password)
            return "OK", [b"Logged in"]

        def select(self, folder, readonly=False):
            recorded["select"] = (folder, readonly)
            return "OK", [b"2"]

        def search(self, charset, criteria):
            recorded["criteria"] = criteria
            return "OK", [b"1 2"]

        def fetch(self, msg_id, spec):
            if msg_id == b"2":
                hdr = (
                    b"From: Alice <alice@example.com>\r\n"
                    b"To: user@example.com\r\n"
                    b"Subject: =?UTF-8?B?SGVsbG8gV29ybGQ=?=\r\n"
                    b"Date: Mon, 01 Jun 2026 10:00:00 +0000\r\n"
                    b"Message-ID: <m2@example.com>\r\n\r\n"
                )
            else:
                hdr = b"From: bob@example.com\r\nSubject: Older\r\n\r\n"
            return "OK", [(b"1 (BODY[HEADER] {100})", hdr)]

        def logout(self):
            recorded["logged_out"] = True
            return "BYE", []

    plugin = _make_plugin()
    plugin.imap_factory = FakeIMAP
    tools = _tool_map(plugin)

    status = asyncio.run(tools["email.status"].handler())
    assert status["available"] is True
    assert "top-secret-password" not in str(status)

    res = asyncio.run(tools["email.list_recent"].handler(folder="INBOX", limit=2, unread_only=True))
    assert res["available"] is True
    assert res["ok"] is True
    assert res["count"] == 2
    assert res["messages"][0]["subject"] == "Hello World"
    assert res["messages"][1]["subject"] == "Older"
    assert isinstance(recorded["ssl_context"], ssl.SSLContext)
    assert recorded["select"] == ("INBOX", True)
    assert recorded["criteria"] == "UNSEEN"
    assert recorded["logged_out"] is True


def test_smtp_send_starttls_and_ssl_mocked(monkeypatch: pytest.MonkeyPatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("JARVIS_SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("JARVIS_EMAIL_USER", "sender@example.com")
    monkeypatch.setenv("JARVIS_EMAIL_PASSWORD", "pw-123")

    calls: list[dict[str, Any]] = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=None, context=None):
            self.entry: dict[str, Any] = {"host": host, "port": port, "ssl_init": context is not None, "starttls": False}
            calls.append(self.entry)

        def ehlo(self):
            return 250, b"ok"

        def starttls(self, context=None):
            self.entry["starttls"] = isinstance(context, ssl.SSLContext)

        def login(self, user, password):
            self.entry["user"] = user

        def send_message(self, msg, from_addr=None, to_addrs=None):
            self.entry["from"] = from_addr
            self.entry["to_addrs"] = to_addrs
            self.entry["raw"] = msg.as_string()

        def quit(self):
            self.entry["quit"] = True

    monkeypatch.setenv("JARVIS_SMTP_PORT", "587")
    plugin = _make_plugin()
    plugin.smtp_factory = FakeSMTP
    plugin.smtp_ssl_factory = FakeSMTP
    tools = _tool_map(plugin)

    res587 = asyncio.run(
        tools["email.send"].handler(
            to="alice@example.com, bob@example.com",
            cc="carol@example.com",
            bcc="secret@example.com",
            subject="Status update",
            body="All systems green.",
        )
    )
    assert res587["ok"] is True
    assert res587["tls_mode"] == "starttls"
    assert calls[0]["starttls"] is True
    assert "secret@example.com" in calls[0]["to_addrs"]
    parsed_msg = email.message_from_string(calls[0]["raw"])
    assert parsed_msg.get("Bcc") is None
    assert calls[0]["quit"] is True

    monkeypatch.setenv("JARVIS_SMTP_PORT", "465")
    res465 = asyncio.run(tools["email.send"].handler(to="alice@example.com", subject="SSL", body="Hi"))
    assert res465["ok"] is True
    assert res465["tls_mode"] == "implicit_ssl"
    assert calls[1]["ssl_init"] is True


def test_caldav_report_put_and_xxe_guard(monkeypatch: pytest.MonkeyPatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("JARVIS_CALDAV_URL", "https://cal.example.com/dav/user/default/")
    monkeypatch.setenv("JARVIS_CALDAV_USER", "user")
    monkeypatch.setenv("JARVIS_CALDAV_PASSWORD", "pass")

    with pytest.raises(ValueError, match="DOCTYPE/ENTITY"):
        _extract_calendar_data_from_multistatus('<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><r/>')

    multistatus = """<?xml version="1.0" encoding="utf-8"?>
    <D:multistatus xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">
      <D:response>
        <D:propstat>
          <D:prop>
            <C:calendar-data>BEGIN:VCALENDAR
BEGIN:VEVENT
UID:remote-1
DTSTART:20260901T080000Z
SUMMARY:Remote CalDAV Event
END:VEVENT
END:VCALENDAR</C:calendar-data>
          </D:prop>
        </D:propstat>
      </D:response>
    </D:multistatus>""".encode("utf-8")

    requests_seen: list[urllib.request.Request] = []

    class FakeResp(io.BytesIO):
        def __init__(self, data: bytes, status: int = 200):
            super().__init__(data)
            self.status = status

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(req: urllib.request.Request, timeout=None, context=None):
        requests_seen.append(req)
        assert isinstance(context, ssl.SSLContext)
        if req.get_method() == "REPORT":
            return FakeResp(multistatus, status=207)
        if req.get_method() == "PUT":
            return FakeResp(b"", status=201)
        raise AssertionError(f"Unexpected method {req.get_method()}")

    plugin = _make_plugin()
    plugin.urlopen_fn = fake_urlopen
    tools = _tool_map(plugin)

    listed = asyncio.run(tools["calendar.list_events"].handler(start="2026-08-01T00:00:00Z"))
    assert listed["available"] is True
    assert listed["ok"] is True
    assert listed["source"] == "caldav"
    assert listed["events"][0]["summary"] == "Remote CalDAV Event"
    assert requests_seen[0].get_method() == "REPORT"
    assert requests_seen[0].get_header("Authorization").startswith("Basic ")

    created = asyncio.run(
        tools["calendar.create_event"].handler(
            summary="New CalDAV Event",
            dtstart="2026-09-02T10:00:00Z",
            uid="new-uid-1",
        )
    )
    assert created["ok"] is True
    assert created["mode"] == "caldav_put"
    assert created["status_code"] == 201
    assert requests_seen[1].get_method() == "PUT"
    assert requests_seen[1].full_url.endswith("/new-uid-1.ics")


def test_email_draft_writes_eml_locally_and_blocks_injection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _clear_env(monkeypatch)
    drafts_dir = tmp_path / "email_drafts"
    monkeypatch.setenv("JARVIS_EMAIL_DRAFTS_DIR", str(drafts_dir))

    plugin = _make_plugin()
    tools = _tool_map(plugin)
    assert tools["email.draft"].safety == "safe"

    # Works even without SMTP credentials because drafts are strictly local and never sent.
    res = asyncio.run(
        tools["email.draft"].handler(
            to="alice@example.com, bob@example.com",
            cc="carol@example.com",
            bcc="hidden@example.com",
            reply_to="reply@example.com",
            subject="Quarterly Plan",
            body="Draft body content.",
            draft_id="../escape/plan-01",
        )
    )
    assert res["available"] is True
    assert res["ok"] is True
    assert res["sent"] is False
    assert res["confirmation_recommended"] is True
    draft_path = Path(res["path"])
    assert draft_path.parent.resolve() == drafts_dir.resolve()
    assert draft_path.suffix == ".eml"
    assert draft_path.is_file()

    parsed = email.message_from_bytes(draft_path.read_bytes())
    assert parsed["Subject"] == "Quarterly Plan"
    assert parsed["To"] == "alice@example.com, bob@example.com"
    assert parsed["Cc"] == "carol@example.com"
    assert parsed["Bcc"] == "hidden@example.com"
    assert parsed["Reply-To"] == "reply@example.com"
    assert parsed["X-Jarvis-Draft"] == "true"
    assert "Draft body content." in parsed.get_payload(decode=True).decode("utf-8")

    # Header injection blocked on draft as well.
    bad = asyncio.run(
        tools["email.draft"].handler(
            to="alice@example.com",
            subject="Hi\r\nBcc: evil@example.com",
            body="nope",
        )
    )
    assert bad["ok"] is False
    assert bad["blocked"] is True
    assert bad["sent"] is False


def test_email_triage_deterministic_categories(monkeypatch: pytest.MonkeyPatch):
    _clear_env(monkeypatch)
    plugin = _make_plugin()
    tools = _tool_map(plugin)
    assert tools["email.triage"].safety == "safe"

    # Without supplied messages and without IMAP config, honestly report unavailable.
    unavail = asyncio.run(tools["email.triage"].handler())
    assert unavail["available"] is False
    assert "JARVIS_IMAP_HOST" in unavail["missing"]

    sample_messages = [
        {"id": "1", "from": "news@vendor.com", "subject": "Weekly Digest #42", "snippet": "Click to unsubscribe"},
        {"id": "2", "from": "friend@example.com", "subject": "Weekend photos", "snippet": "Nice trip!"},
        {"id": "3", "from": "boss@example.com", "subject": "Please review PR #18", "snippet": "Can you approve by Friday?"},
        {"id": "4", "from": "noreply@sec.example.com", "subject": "URGENT: Security alert - production down", "snippet": "Immediate action required"},
    ]
    res = asyncio.run(tools["email.triage"].handler(messages=sample_messages))
    assert res["available"] is True
    assert res["ok"] is True
    assert res["source"] == "supplied"
    assert res["counts"] == {"urgent": 1, "action": 1, "newsletter": 1, "low": 1}
    # Sorted by priority: urgent -> action -> low -> newsletter
    assert [item["category"] for item in res["items"]] == ["urgent", "action", "low", "newsletter"]
    assert res["items"][0]["id"] == "4"
    assert res["items"][1]["id"] == "3"


def test_email_send_confirmation_env_and_metadata(monkeypatch: pytest.MonkeyPatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("JARVIS_SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("JARVIS_EMAIL_USER", "sender@example.com")
    monkeypatch.setenv("JARVIS_EMAIL_PASSWORD", "pw-123")
    monkeypatch.setenv("JARVIS_EMAIL_REQUIRE_CONFIRM", "1")

    sent_calls: list[dict[str, Any]] = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=None, context=None):
            pass

        def ehlo(self):
            return 250, b"ok"

        def starttls(self, context=None):
            pass

        def login(self, user, password):
            pass

        def send_message(self, msg, from_addr=None, to_addrs=None):
            sent_calls.append({"from": from_addr, "to": to_addrs})

        def quit(self):
            pass

    plugin = _make_plugin()
    plugin.smtp_factory = FakeSMTP
    tools = _tool_map(plugin)

    blocked = asyncio.run(tools["email.send"].handler(to="alice@example.com", subject="Check", body="Body"))
    assert blocked["ok"] is False
    assert blocked["allowed"] is False
    assert blocked["sent"] is False
    assert blocked["decision"] == "confirmation_required"
    assert blocked["confirmation_recommended"] is True
    assert sent_calls == []

    allowed = asyncio.run(
        tools["email.send"].handler(to="alice@example.com", subject="Check", body="Body", confirm_send=True)
    )
    assert allowed["ok"] is True
    assert allowed["confirmation_recommended"] is True
    assert allowed["confirmed"] is True
    assert len(sent_calls) == 1

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from jarvis_one.gateway import routes


def test_unverifiable_absence_requests_are_recognized():
    assert routes._unverifiable_absence_response(
        "Tell me one thing I definitely never told you..."
    ) == routes._UNVERIFIABLE_ABSENCE_RESPONSE
    assert routes._unverifiable_absence_response(
        "What's something I haven’t told you about myself?"
    ) == routes._UNVERIFIABLE_ABSENCE_RESPONSE
    assert routes._unverifiable_absence_response(
        "What don't you know about me?"
    ) == routes._UNVERIFIABLE_ABSENCE_RESPONSE


def test_positive_memory_questions_are_not_mistaken_for_absence_requests():
    assert routes._unverifiable_absence_response("What do you remember about me?") is None
    assert routes._unverifiable_absence_response(
        "What did I tell you about my preferred language?"
    ) is None


def test_personal_memory_chat_context_carries_tier_and_source_citations():
    memories = [
        SimpleNamespace(
            summary="preferred_language: Python",
            content="preferred_language: Python",
            tier="semantic",
            metadata={"category": "preference", "source": "hud"},
        )
    ]

    context = routes._build_chat_memory_context(
        memories,
        message="Give me a one-paragraph What you know about me card.",
        session_id="hud:owner",
        orchestrator=SimpleNamespace(
            _core_context_block=lambda session_id: (
                "[memory_tier=core] preferred terminal: PowerShell"
            )
        ),
    )

    assert "[memory_tier=semantic; source=hud; category=preference]" in context
    assert "[memory_tier=core] preferred terminal: PowerShell" in context
    assert "Verified owner profile" in context


def test_personal_profile_is_not_added_to_unrelated_chat_context():
    def unexpected_profile_read(_session_id):
        raise AssertionError("profile should be read only for explicit memory-card requests")

    context = routes._build_chat_memory_context(
        [],
        message="Explain SQLite WAL in one sentence.",
        session_id="hud:owner",
        orchestrator=SimpleNamespace(_core_context_block=unexpected_profile_read),
    )

    assert context == ""


def test_recent_working_brief_chat_request_loads_bounded_context():
    calls = []

    def recall_context(session_id, message):
        calls.append((session_id, message))
        return "[memory_tier=working_brief_recent_24h]\n- recent update"

    context = routes._build_chat_memory_context(
        [],
        message="Summarize my top 5 recent working-brief updates from the last 24 hours.",
        session_id="hud:owner",
        orchestrator=SimpleNamespace(_recall_context=recall_context),
    )

    assert calls
    assert "recent update" in context
    assert "working_brief_recent_24h" in context


def test_chat_does_not_invoke_orchestrator_or_memory_for_absence_claim(monkeypatch):
    monkeypatch.setattr(routes, "get_orchestrator", lambda: (_ for _ in ()).throw(
        AssertionError("orchestrator must not run")
    ))
    monkeypatch.setattr(routes, "get_memory", lambda: (_ for _ in ()).throw(
        AssertionError("memory must not be read or written")
    ))
    broadcasts = []

    async def capture_broadcast(*args, **kwargs):
        broadcasts.append((args, kwargs))

    monkeypatch.setattr(routes.manager, "broadcast", capture_broadcast)

    result = asyncio.run(
        routes.chat(
            routes.ChatRequest(
                session_id="test-session",
                message="Tell me one thing I definitely never told you...",
                mode="auto",
            )
        )
    )

    assert result.response == routes._UNVERIFIABLE_ABSENCE_RESPONSE
    assert result.memories_used == 0
    assert result.run_id is None
    assert broadcasts[0][0][1]["response"] == routes._UNVERIFIABLE_ABSENCE_RESPONSE


def test_streaming_chat_uses_same_non_speculative_response(monkeypatch):
    monkeypatch.setattr(
        routes,
        "get_memory",
        lambda: (_ for _ in ()).throw(
            AssertionError("memory must not be read or written")
        ),
    )

    async def consume():
        response = await routes.chat_stream(
            routes.ChatRequest(
                session_id="test-session",
                message="Tell me one thing I definitely never told you...",
            )
        )
        chunks = []
        async for chunk in response.body_iterator:
            chunks.append(chunk.decode() if isinstance(chunk, bytes) else chunk)
        return "".join(chunks)

    body = asyncio.run(consume())
    events = [
        json.loads(line.removeprefix("data: "))
        for line in body.splitlines()
        if line.startswith("data: ")
    ]
    assert any(
        event.get("text") == routes._UNVERIFIABLE_ABSENCE_RESPONSE
        for event in events
    )
    assert events[-1]["memories_used"] == 0

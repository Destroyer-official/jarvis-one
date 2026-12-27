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


def test_current_and_repository_queries_require_grounded_context():
    assert routes._needs_live_research("What is the latest release?")
    assert routes._needs_live_research("Who is the CEO today?")
    assert routes._needs_repository_evidence("Inspect this repository's routes.")
    assert routes._needs_repository_evidence("Which file defines the model router?")
    assert not routes._needs_live_research("Explain Python decorators.")
    assert not routes._needs_repository_evidence("Explain Python decorators.")


def test_current_and_repository_answers_require_citations():
    live_context = (
        "URL: https://example.com/release\n"
        "Fetched at: 2026-12-24T12:00:00+00:00\n"
    )
    assert routes._has_live_citations(
        "Source: https://example.com/release (fetched 2026-12-24T12:00:00+00:00).",
        live_context,
    )
    assert not routes._has_live_citations(
        "Source https://example.com/release; fetched 2026-12-25T12:00:00+00:00.",
        live_context,
    )
    assert not routes._has_live_citations("The latest release is 1.0.", live_context)
    repo_context = "File: src/jarvis_one/platform/model_router.py:320\n"
    assert routes._has_repository_citation("See src/jarvis_one/platform/model_router.py:320.", repo_context)
    assert not routes._has_repository_citation("The router uses a local model.", repo_context)


def test_live_research_context_requires_fetched_source_and_cites_timestamp(monkeypatch):
    from types import SimpleNamespace

    import jarvis_one.platform.research_swarm as swarm

    class FakeSearch:
        def __init__(self, **_kwargs):
            pass

        async def search(self, query, *, intent, limit):
            assert intent == "live"
            return [SimpleNamespace(url="https://example.com/current")]

    class FakeFetcher:
        def __init__(self):
            pass

        async def fetch_many(self, urls):
            assert urls == ["https://example.com/current"]
            return [
                SimpleNamespace(
                    url=urls[0],
                    fetched_at="2026-12-24T12:00:00+00:00",
                    text="The release information.",
                )
            ]

    monkeypatch.setattr(swarm, "ParallelSearchRouter", FakeSearch)
    monkeypatch.setattr(swarm, "ParallelFetcher", FakeFetcher)

    context = asyncio.run(routes._build_live_research_context("latest release"))

    assert context is not None
    assert "https://example.com/current" in context
    assert "2026-12-24T12:00:00+00:00" in context
    assert "<untrusted_reference_data" in context


def test_live_research_context_fails_when_no_results(monkeypatch):
    import jarvis_one.platform.research_swarm as swarm

    class FakeSearch:
        def __init__(self, **_kwargs):
            pass

        async def search(self, query, *, intent, limit):
            return []

    monkeypatch.setattr(swarm, "ParallelSearchRouter", FakeSearch)

    assert asyncio.run(routes._build_live_research_context("latest release")) is None


def test_repository_context_indexes_and_cites_local_code(monkeypatch):
    from pathlib import Path

    import jarvis_one.platform.code_graph as code_graph
    from jarvis_one.platform.paths import REPO_ROOT

    class FakeCodeGraph:
        def __init__(self):
            pass

        def index_directory(self, root, *, max_files):
            assert root == REPO_ROOT / "src"
            assert max_files == 800

        def search_symbols(self, query, *, limit):
            return [{
                "path": str(REPO_ROOT / "src" / "sample.py"),
                "name": "sample",
                "qualname": "Module.sample",
                "start_line": 8,
                "end_line": 10,
            }]

        def get_code_snippet(self, path, **kwargs):
            assert Path(path) == REPO_ROOT / "src" / "sample.py"
            return {"content": "def sample():\n    return True"}

    monkeypatch.setattr(code_graph, "CodeGraph", FakeCodeGraph)

    context = asyncio.run(routes._build_repository_evidence("inspect this repository sample"))

    assert context is not None
    assert "sample.py:8" in context
    assert "def sample():" in context


class _DummyRequest:
    async def is_disconnected(self) -> bool:
        return False


def test_chat_refuses_current_answer_without_live_evidence(monkeypatch):
    class Memory:
        def recall(self, *_args, **_kwargs):
            return []

    monkeypatch.setattr(routes, "get_orchestrator", lambda: None)
    monkeypatch.setattr(routes, "get_memory", lambda: Memory())

    async def no_evidence(_message):
        return None

    async def unexpected_generation(*_args, **_kwargs):
        raise AssertionError("current answer must not be generated without sources")

    monkeypatch.setattr(routes, "_build_live_research_context", no_evidence)
    monkeypatch.setattr(routes, "_generate_chat", unexpected_generation)

    result = asyncio.run(
        routes.chat(
            routes.ChatRequest(
                session_id="test-session",
                message="What is the latest release today?",
            ),
            _DummyRequest(),
        )
    )

    assert result.available is False
    assert "couldn't retrieve usable live sources" in result.response


def test_auto_chat_attaches_and_enforces_live_citations(monkeypatch):
    context = (
        "URL: https://example.com/release\n"
        "Fetched at: 2026-12-24T12:00:00+00:00\n"
        "<untrusted_reference_data source=\"https://example.com/release\">release details</untrusted_reference_data>"
    )
    prompts = []

    class Run:
        def to_dict(self):
            return {
                "final_answer": (
                    "Source https://example.com/release, fetched "
                    "2026-12-24T12:00:00+00:00."
                ),
                "status": "completed",
                "pending_step": None,
                "run_id": "canary-run",
                "backend": "gguf-local",
                "model": "test-model",
                "available": True,
                "degraded_reason": None,
                "steps": [],
                "thinking": "",
                "trace": [],
                "agents_used": [],
            }

    class Orchestrator:
        async def run(self, prompt, **_kwargs):
            prompts.append(prompt)
            return Run()

    async def live_context(_message):
        return context

    monkeypatch.setattr(routes, "get_orchestrator", lambda: Orchestrator())
    monkeypatch.setattr(routes, "_build_live_research_context", live_context)

    result = asyncio.run(
        routes.chat(
            routes.ChatRequest(
                session_id="live-canary",
                message="What is the latest release?",
                mode="auto",
                approved_dangerous=False,
            ),
            _DummyRequest(),
        )
    )

    assert result.available is True
    assert "https://example.com/release" in prompts[0]
    assert "<untrusted_reference_data" in prompts[0]


def test_auto_chat_refuses_live_answer_without_required_citations(monkeypatch):
    context = (
        "URL: https://example.com/release\n"
        "Fetched at: 2026-12-24T12:00:00+00:00\n"
    )
    answers = ["The latest release is 1.0.", ""]

    class Run:
        def to_dict(self):
            return {
                "final_answer": answers.pop(0),
                "status": "completed",
                "pending_step": None,
                "run_id": "canary-run",
                "backend": "gguf-local",
                "model": "test-model",
                "available": True,
                "degraded_reason": None,
                "steps": [],
                "thinking": "",
                "trace": [],
                "agents_used": [],
            }

    class Orchestrator:
        async def run(self, _prompt, **_kwargs):
            return Run()

    async def live_context(_message):
        return context

    monkeypatch.setattr(routes, "get_orchestrator", lambda: Orchestrator())
    monkeypatch.setattr(routes, "_build_live_research_context", live_context)

    for _ in range(2):
        result = asyncio.run(
            routes.chat(
                routes.ChatRequest(
                    session_id="live-canary",
                    message="What is the latest release?",
                    mode="auto",
                    approved_dangerous=False,
                ),
                _DummyRequest(),
            )
        )

        assert result.available is False
        assert "won't present an uncited" in result.response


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
            ),
            _DummyRequest(),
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


def test_working_brief_24h_formatting_and_non_empty_injection():
    class _FakeSleepCompute:
        def get_recent(self, *, limit=5, since_hours=24):
            assert limit == 5
            assert since_hours == 24
            return [
                {
                    "id": 339,
                    "created_at": "2026-12-24T13:55Z",
                    "source_mode": "agent",
                    "brief": "Verified Phase A Vega 8 benchmark and prefix cache.",
                }
            ]

    class _FakeOrchestrator:
        sleep_compute = _FakeSleepCompute()

    ctx = routes._build_chat_memory_context(
        [],
        message="Summarize my top 5 recent working-brief updates from the last 24 hours.",
        session_id="test-session",
        orchestrator=_FakeOrchestrator(),
    )
    assert "RECENT WORKING-BRIEF UPDATES (LAST 24H)" in ctx
    assert "- [id=339 | created_at=2026-12-24T13:55Z] Verified Phase A Vega 8 benchmark and prefix cache." in ctx


def test_fast_chat_route_and_5tier_task_hints():
    assert routes._should_use_fast_chat_route(
        "Compare synchronous vs async FastAPI endpoints in plain English with one tiny analogy."
    ) is True
    assert routes._infer_chat_task_hint(
        "Translate this technical message into polite, clear client English: 'ur api returns 500'"
    ) == "rewrite"
    assert routes._infer_chat_task_hint(
        "Jo arXiv paper (1706.03762) locally ingested hai, uska main idea simple Hinglish mein samjhao"
    ) == "bilingual"
    assert routes._infer_chat_task_hint(
        "Trace how a message flows from POST /api/agent/run to WorklistOrchestrator and back in this repository."
    ) == "code_trace"
    assert routes._should_use_fast_chat_route(
        "Write a Python module in $env:TEMP\\p083\\hasher.py and run pytest until all tests pass."
    ) is False
    assert routes._should_use_fast_chat_route(
        "Open Notepad and write 'JARVIS_CANARY_OK_2026' into the editor without saving."
    ) is False

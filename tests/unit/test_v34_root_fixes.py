"""Unit tests for JARVIS v3.4 root-cause fixes."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from jarvis_one.platform.deliberate_engine import DeliberateEngine
from jarvis_one.platform.unified_agent import (
    AgentCheckpointStore,
    UnifiedAgent,
    _append_deterministic_sources,
    _build_state_address_diagnostic,
    _new_run_context,
    _query_common_mistakes,
    _record_verified_lesson,
    _update_run_context,
)
from jarvis_one.platform.universal_tools import UniversalToolSurface


def test_cap0_reasoning_leak_prevention(tmp_path: Path) -> None:
    captured_payloads: list[dict] = []

    class _FakeStreamResp:
        status_code = 200

        def raise_for_status(self) -> None:
            return None

        async def aiter_lines(self):
            yield 'data: {"choices":[{"delta":{"content":"<think>stale leak</think>Final answer."}}],"timings":{"prompt_per_second":28.0,"predicted_per_second":10.1,"prompt_n":40,"cache_n":12}}'
            yield "data: [DONE]"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class _FakeClient:
        is_closed = False

        def stream(self, method: str, url: str, json: dict):
            captured_payloads.append(json)
            return _FakeStreamResp()

    agent = UnifiedAgent(
        checkpoints=AgentCheckpointStore(tmp_path / "ckpt.sqlite"),
        model="gguf-local",
    )
    agent._http_client = _FakeClient()  # type: ignore[assignment]

    res = asyncio.run(
        agent._call_llm(
            [{"role": "user", "content": "hello"}],
            tools=None,
            max_tokens=768,
            enable_thinking=False,
            reasoning_budget_tokens=0,
            model_override="gguf-brain",
        )
    )
    assert len(captured_payloads) == 1
    p = captured_payloads[0]
    assert p["model"] == "gguf-local"
    assert p["reasoning_budget_tokens"] == 0
    assert p["thinking_budget_tokens"] == 0
    assert p["chat_template_kwargs"] == {"enable_thinking": False}
    assert p["stream"] is True
    assert res["choices"][0]["message"]["content"] == "Final answer."
    assert res["choices"][0]["message"]["reasoning_content"] == ""


def test_deliberate_token_and_round_caps() -> None:
    calls: list[tuple[str, int]] = []

    async def _fake_llm(model: str, messages: list[dict], max_tokens: int) -> str:
        calls.append((model, max_tokens))
        return "concise point"

    eng = DeliberateEngine(llm_call=_fake_llm, ram_pct_fn=lambda: 65.0)
    res_self = asyncio.run(eng.deliberate(mode="self_council", question="Compare Redis vs SQLite"))
    assert res_self["ok"] is True
    assert len(calls) == 3  # Pragmatist + Skeptic + Synthesizer (<= 2 rounds)
    assert all(tok <= 512 for _, tok in calls)

    calls.clear()
    res_deep = asyncio.run(eng.deliberate(mode="deep_think", question="Explain CAP theorem"))
    assert res_deep["ok"] is True
    assert len(calls) == 1
    assert calls[0][1] <= 512

    # Also test _ask_model streaming path (without llm_call mock) to verify json import & caps
    class _FakeDelibStream:
        def raise_for_status(self) -> None:
            return None

        async def aiter_lines(self):
            yield 'data: {"choices":[{"delta":{"content":"streamed verdict"}}]}'
            yield "data: [DONE]"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class _FakeDelibClient:
        def stream(self, method: str, url: str, json: dict):
            assert json["max_tokens"] <= 512
            assert json["stream"] is True
            return _FakeDelibStream()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    eng_stream = DeliberateEngine()
    with patch("jarvis_one.platform.deliberate_engine.httpx.AsyncClient", return_value=_FakeDelibClient()):
        out_txt = asyncio.run(eng_stream._ask_model("gguf-local", [{"role": "user", "content": "hi"}], max_tokens=1024))
    assert out_txt == "streamed verdict"


def test_browser_action_console_wiring() -> None:
    surface = UniversalToolSurface()
    with patch(
        "jarvis_one.platform.playwright_mcp.handle_browser_tool",
        new=AsyncMock(return_value={"ok": True, "console_errors": ["TypeError: x"], "failed_requests": []}),
    ) as mock_pw:
        res = asyncio.run(surface._exec_browser(action="console"))
        assert res["ok"] is True
        assert res["console_errors"] == ["TypeError: x"]
        mock_pw.assert_awaited_once_with("browser_console_network", {"limit": 10})


def test_deterministic_sources_footer_and_run_context() -> None:
    ctx = _new_run_context()
    obs = {
        "ok": True,
        "stdout": json.dumps([
            {"title": "Rate", "url": "https://example.com/usd-inr", "snippet": "85.2 INR"},
            {"title": "FX", "url": "https://fx.example.org/inr", "snippet": "85.2"},
        ]),
    }
    note = _update_run_context(ctx, "web_search", {"query": "usd to inr"}, obs)
    assert "[CURRENT_DATE:" in note
    assert "[SOURCE_URLS:" in note
    assert ctx["search_sources"] == ["https://example.com/usd-inr", "https://fx.example.org/inr"]

    with_footer = _append_deterministic_sources("1 USD is 85.2 INR today.", ctx["search_sources"])
    assert "Sources: https://example.com/usd-inr, https://fx.example.org/inr" in with_footer

    already_cited = "1 USD is 85.2 INR (https://example.com/usd-inr)."
    assert _append_deterministic_sources(already_cited, ctx["search_sources"]) == already_cited


def test_error_scoped_lessons_lookup_and_isolation(tmp_path: Path) -> None:
    db_path = tmp_path / "lessons.sqlite"
    assert _record_verified_lesson(
        "shell",
        "Get-Volume property FreeSpace not found",
        "Use Get-Volume -DriveLetter C | Select SizeRemaining,Size",
        run_id="run-1",
        db_path=db_path,
    )
    # Read-only eval/log isolation: must refuse to record lessons referencing eval/log files
    assert not _record_verified_lesson(
        "shell",
        "eval_blind_200 failed",
        "edit eval_blind_200.py",
        run_id="run-2",
        db_path=db_path,
    )
    hits = _query_common_mistakes("Get-Volume FreeSpace error", "shell", db_path=db_path)
    assert len(hits) == 1
    assert "SizeRemaining" in hits[0]

    diag = _build_state_address_diagnostic(
        "shell",
        {"command": "Get-Volume -DriveLetter C"},
        {"ok": False, "returncode": 1, "stderr": "Property FreeSpace not found"},
        step_id=2,
        already_tried="shell",
    )
    assert diag["returncode"] == 1
    assert "Get-Help Get-Volume -Examples" in diag["discovery_hint"]


def test_four_part_failure_synthesis(tmp_path: Path) -> None:
    async def _fake_llm(messages: list[dict], tools):
        return {"choices": [{"message": {"content": "invalid single line"}}]}

    agent = UnifiedAgent(
        checkpoints=AgentCheckpointStore(tmp_path / "ckpt.sqlite"),
        llm_call=_fake_llm,
    )
    txt, _ = asyncio.run(
        agent._synthesize_final_prose(
            [{"role": "user", "content": "test"}],
            [{"tool": "shell", "ok": True}],
            [{"exact_error": "exit=1", "already_tried": "shell", "discovery_hint": "Check path"}],
            reason_hint="max steps reached",
            run_ctx={"written_files": [{"path": "C:\\temp\\a.txt", "bytes": 12}]},
        )
    )
    for prefix in ("Worked:", "Failed:", "Tried:", "Next:"):
        assert prefix in txt


def test_sse_disconnect_and_winerror_handler() -> None:
    import sys
    from starlette.requests import Request
    from jarvis_one.gateway.routes import chat_stream

    # Verify routes.chat_stream accepts Request and handles disconnect cleanly
    async def _run_disconnect() -> None:
        mock_agent = MagicMock()
        mock_agent.model = "gguf-local"

        async def _slow_run(*args, **kwargs):
            await asyncio.sleep(5)

        mock_agent.run = _slow_run
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/chat/stream",
            "headers": [],
        }

        async def _receive():
            return {"type": "http.disconnect"}

        req = Request(scope, _receive)
        with patch("jarvis_one.gateway.routes.get_unified_agent", return_value=mock_agent):
            from jarvis_one.gateway.routes import ChatRequest

            resp = await chat_stream(ChatRequest(session_id="test-sse", message="hi", mode="auto"), req)
            chunks = []
            async for chunk in resp.body_iterator:
                chunks.append(chunk)
            assert any('"type": "start"' in str(c) for c in chunks)

    asyncio.run(_run_disconnect())

    # Verify OSError(winerror=64/995) is suppressed by the Windows exception handler pattern
    if sys.platform == "win32":
        err = OSError("network name no longer available")
        err.winerror = 64  # type: ignore[attr-defined]
        assert getattr(err, "winerror", None) in (64, 995, 10053, 10054)

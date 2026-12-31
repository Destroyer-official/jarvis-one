"""Unit tests for JARVIS v3.4.1 polish fixes."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from jarvis_one.platform.research_swarm import ParallelSearchRouter, SearchResult
from jarvis_one.platform.unified_agent import (
    AgentCheckpointStore,
    UnifiedAgent,
    _new_run_context,
    _update_run_context,
)


def test_sse_keepalive_comments_emitted_during_silent_work() -> None:
    from starlette.requests import Request
    from jarvis_one.gateway import routes as routes_mod

    async def _run() -> None:
        mock_agent = MagicMock()
        mock_agent.model = "gguf-local"

        async def _slow_run(*args, **kwargs):
            await asyncio.sleep(0.08)
            res = MagicMock()
            res.run_id = "r1"
            res.backend = "gguf-local"
            res.model = "gguf-local"
            res.available = True
            res.thinking = ""
            res.steps = []
            res.trace = []
            res.timings = {"peak_effort_tier": "off", "final_effort_tier": "off"}
            res.response = "done"
            return res

        mock_agent.run = _slow_run
        scope = {"type": "http", "method": "POST", "path": "/api/chat/stream", "headers": []}

        async def _receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        req = Request(scope, _receive)
        orig_monotonic = routes_mod.time.monotonic
        ticks = iter([0.0, 16.0, 16.1, 16.2, 16.3, 16.4])
        with (
            patch("jarvis_one.gateway.routes.get_unified_agent", return_value=mock_agent),
            patch.object(routes_mod.time, "monotonic", side_effect=lambda: next(ticks, orig_monotonic())),
        ):
            resp = await routes_mod.chat_stream(
                routes_mod.ChatRequest(session_id="ka-1", message="hi", mode="auto"),
                req,
            )
            chunks = [str(c) async for c in resp.body_iterator]
        assert any(": keepalive" in c for c in chunks)
        assert any('"type": "done"' in c for c in chunks)

    asyncio.run(_run())


def test_download_verified_stop_signal_in_run_context(tmp_path: Path) -> None:
    dl = tmp_path / "VSCodeUserSetup.exe"
    dl.write_bytes(b"x" * (2 * 1024 * 1024))
    ctx = _new_run_context()
    note = _update_run_context(
        ctx,
        "browser",
        {"action": "download", "ref": "e4"},
        {"ok": True, "saved_path": str(dl)},
    )
    assert "download_verified:" in note
    assert "2.0 MB" in note
    assert "file is saved on disk" in note
    assert ctx["downloaded_files"][0]["verified"] is True


def test_web_search_429_and_empty_hit_fallback() -> None:
    router = ParallelSearchRouter()

    class _FakeDDGS:
        def __init__(self, timeout: int = 5) -> None:
            pass

        def text(self, query: str, backend: str = "auto", max_results: int = 5):
            if backend == "auto":
                raise RuntimeError("HTTP 429 Too Many Requests")
            return []

    fake_fb = [SearchResult("USD to INR", "https://example.com/usd-inr", "93.7 INR", lane="http_fallback:bing_rss")]
    with (
        patch("ddgs.DDGS", _FakeDDGS),
        patch.object(router, "_http_fallback_search", new=AsyncMock(return_value=fake_fb)),
        patch.object(router, "search_lane_a", new=AsyncMock(return_value=[])),
        patch.object(router, "search_lane_b", new=AsyncMock(return_value=[])),
        patch.object(router, "search_lane_d", new=AsyncMock(return_value=[])),
    ):
        res = asyncio.run(router.search("USD to INR exchange rate", intent="general", limit=5))
    assert len(res) == 1
    assert res[0].url == "https://example.com/usd-inr"
    assert "auto" in router._breaker_until


def test_peak_effort_tier_and_final_effort_tier_telemetry(tmp_path: Path) -> None:
    turn_counter = {"n": 0}

    async def _fake_llm(messages: list[dict], tools):
        turn_counter["n"] += 1
        if turn_counter["n"] == 1:
            return {
                "choices": [{
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{
                            "id": "c1",
                            "type": "function",
                            "function": {"name": "shell", "arguments": '{"command": "bad_cmd"}'},
                        }],
                    }
                }]
            }
        if turn_counter["n"] == 2:
            return {
                "choices": [{
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{
                            "id": "c2",
                            "type": "function",
                            "function": {"name": "shell", "arguments": '{"command": "good_cmd"}'},
                        }],
                    }
                }]
            }
        return {"choices": [{"message": {"role": "assistant", "content": "Recovered cleanly."}}]}

    ckpt_store = AgentCheckpointStore(tmp_path / "ckpt.sqlite")
    agent = UnifiedAgent(checkpoints=ckpt_store, llm_call=_fake_llm)
    side_effects = [
        {"ok": False, "returncode": 1, "error": "bad_cmd"},
        {"ok": True, "returncode": 0, "stdout": "ok"},
    ]
    with patch.object(agent.tools, "execute", new=AsyncMock(side_effect=side_effects)):
        res = asyncio.run(agent.run("run something", session_id="peak-1", effort="auto"))

    assert res.timings["peak_effort_tier"] == "medium"
    assert res.timings["final_effort_tier"] == "off"
    assert res.timings["effort_tier"] == "off"
    loaded = ckpt_store.load(res.run_id)
    assert loaded is not None
    assert loaded["peak_effort_tier"] == "medium"
    assert loaded["effort_tier"] == "off"

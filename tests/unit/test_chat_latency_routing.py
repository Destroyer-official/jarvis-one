"""Regression tests for /api/chat Tier-0 reflex ordering, casual gguf-lfm routing, and rerank gating."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from jarvis_one.gateway import routes
from jarvis_one.gateway.app import app
from jarvis_one.platform.memory_api import MemoryAPI, MemoryItem


def test_tier0_reflex_what_time_is_it_runs_before_llm(monkeypatch) -> None:
    llm_called = {"count": 0}

    class _FakeRouter:
        default = "gguf-local"

        async def chat(self, *args, **kwargs):
            llm_called["count"] += 1
            return {"content": "I have no real-time clock access.", "backend": "gguf-local", "model": "gguf-local"}

    class _FakeOrchestrator:
        def _try_early_tier0_reflex(self, goal: str):
            if "time" in goal.lower():
                return ("Check local time", [SimpleNamespace(tool="system.time", arguments={})])
            return None

        async def run(self, goal: str, **kwargs):
            return SimpleNamespace(
                to_dict=lambda: {
                    "run_id": "t0-1",
                    "final_answer": "Local time is 21:05:00.",
                    "available": True,
                    "degraded_reason": None,
                    "status": "completed",
                    "steps": [{"id": 1, "tool": "system.time", "status": "completed"}],
                    "pending_step": None,
                    "backend": "deterministic",
                    "model": "tier0",
                    "thinking": "",
                    "trace": [],
                    "agents_used": [],
                    "sent_at": "2026-12-25T15:35:00Z",
                    "replied_at": "2026-12-25T15:35:00Z",
                }
            )

    monkeypatch.setattr(routes, "get_models", lambda: _FakeRouter())
    monkeypatch.setattr(routes, "get_orchestrator", lambda: _FakeOrchestrator())

    with TestClient(app) as client:
        resp = client.post(
            "/api/chat",
            json={"session_id": "test-lat", "message": "what time is it right now", "mode": "auto"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert llm_called["count"] == 0
        assert body["backend"] == "deterministic"
        assert "no real-time clock access" not in body["response"].lower()
        assert body["timings"]["tier0_check_ms"] >= 0.0


def test_casual_greeting_skips_recall_and_routes_simple(monkeypatch) -> None:
    captured: dict = {}

    class _FakeRouter:
        default = "gguf-local"

        async def chat(self, messages, *, system=None, task_hint=None, **kwargs):
            captured["system"] = system
            captured["task_hint"] = task_hint
            captured["messages"] = messages
            return {
                "content": "Hey! How's it going?",
                "backend": "gguf-lfm",
                "model": "gguf-lfm",
                "timings": {"prompt_n": 18, "cache_n": 96, "prompt_ms": 42.0},
            }

    fake_memory = MagicMock()
    fake_memory.recent_turns.return_value = []
    fake_memory.last_recall_result = {}

    monkeypatch.setattr(routes, "get_models", lambda: _FakeRouter())
    monkeypatch.setattr(routes, "get_orchestrator", lambda: None)
    monkeypatch.setattr(routes, "get_memory", lambda: fake_memory)

    with TestClient(app) as client:
        resp = client.post(
            "/api/chat",
            json={"session_id": "test-lat", "message": "hello", "mode": "auto"},
        )
        assert resp.status_code == 200
        body = resp.json()
        fake_memory.recall.assert_not_called()
        assert captured["task_hint"] == "simple"
        assert captured["system"] == routes.JARVIS_CHAT_SYSTEM_PROMPT
        assert body["backend"] == "gguf-lfm"
        assert body["timings"]["recall_ms"] == 0.0
        assert body["timings"]["llm_cache_n"] == 96


def test_memory_recall_gates_rerank_below_six_candidates(tmp_path) -> None:
    api = MemoryAPI(settings={"memory": {"persist_directory": str(tmp_path), "rerank_enabled": True}})
    items = [
        MemoryItem(
            id=f"m{i}",
            tier="episodic",
            content=f"fact {i}",
            summary=f"fact {i}",
            timestamp="2026-12-25T00:00:00Z",
            session_id="s1",
            relevance=0.9 - i * 0.05,
        )
        for i in range(4)
    ]
    out, info = api._apply_rerank("fact", items, 4, attempt=True, pool_limit=4, min_candidates=6)
    assert len(out) == 4
    assert info["rerank_applied"] is False
    assert "fewer than 6 candidates" in str(info["reason"])

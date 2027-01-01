"""Unit tests for adaptive dynamic thinking effort, escalation, synthesis drop-back, and telemetry."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from typing import Any

from jarvis_one.platform.unified_agent import (
    EFFORT_BUDGET_DEEP,
    EFFORT_BUDGET_HIGH,
    EFFORT_BUDGET_MEDIUM,
    EFFORT_BUDGET_OFF,
    AgentCheckpointStore,
    UnifiedAgent,
    _extract_reasoning_tokens,
    _resolve_turn_budget,
)


def test_resolve_turn_budget_tiers() -> None:
    assert _resolve_turn_budget("fast", turn_idx=0, consecutive_errors=2, masc_drift=True) == ("off", EFFORT_BUDGET_OFF, False)
    assert _resolve_turn_budget("deep", turn_idx=0, consecutive_errors=0, masc_drift=False) == ("high", EFFORT_BUDGET_DEEP, True)
    assert _resolve_turn_budget("deep", turn_idx=0, consecutive_errors=0, masc_drift=False, deep_cap=2048) == ("high", 2048, True)

    assert _resolve_turn_budget("auto", turn_idx=0, consecutive_errors=0, masc_drift=False) == ("off", EFFORT_BUDGET_OFF, False)
    assert _resolve_turn_budget("auto", turn_idx=1, consecutive_errors=1, masc_drift=False) == ("medium", EFFORT_BUDGET_MEDIUM, True)
    assert _resolve_turn_budget("auto", turn_idx=2, consecutive_errors=2, masc_drift=False) == ("high", EFFORT_BUDGET_HIGH, True)
    assert _resolve_turn_budget("auto", turn_idx=1, consecutive_errors=0, masc_drift=True) == ("high", EFFORT_BUDGET_HIGH, True)
    assert _resolve_turn_budget("auto", turn_idx=3, consecutive_errors=0, masc_drift=False) == ("off", EFFORT_BUDGET_OFF, False)


def test_extract_reasoning_tokens() -> None:
    assert _extract_reasoning_tokens({"usage": {"completion_tokens_details": {"reasoning_tokens": 42}}}, "") == 42
    assert _extract_reasoning_tokens({"usage": {"reasoning_tokens": 17}}, "") == 17
    assert _extract_reasoning_tokens({}, "a" * 40) == 10
    assert _extract_reasoning_tokens({}, "") == 0


def test_adaptive_escalation_synthesis_dropback_and_telemetry(tmp_path: Path) -> None:
    db_path = tmp_path / "agent_checkpoints.sqlite"
    store = AgentCheckpointStore(db_path=db_path)
    calls: list[dict[str, Any]] = []
    sse_events: list[dict[str, Any]] = []

    class _FakeTools:
        def __init__(self) -> None:
            self.n = 0

        async def warmup(self) -> dict[str, Any]:
            return {"ok": True}

        async def execute(self, tool_name: str, args: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            self.n += 1
            if self.n <= 2:
                return {"ok": False, "returncode": 1, "stderr": f"boom #{self.n}"}
            return {"ok": True, "returncode": 0, "stdout": "recovered"}

        def close(self) -> None:
            return None

    agent = UnifiedAgent(tools=_FakeTools(), checkpoints=store, max_turns=4)

    async def _spy_call_llm(
        messages: list[dict[str, Any]],
        tools: Any,
        *,
        max_tokens: int = 1536,
        enable_thinking: bool = False,
        reasoning_budget_tokens: int = 0,
        model_override: str | None = None,
        stream_cb: Any = None,
    ) -> dict[str, Any]:
        calls.append({
            "has_tools": tools is not None,
            "enable_thinking": enable_thinking,
            "reasoning_budget_tokens": reasoning_budget_tokens,
        })
        idx = len(calls)
        if idx <= 4 and tools is not None:
            return {
                "choices": [{
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "reasoning_content": "step thought" if reasoning_budget_tokens > 0 else "",
                        "tool_calls": [{
                            "id": f"tc_{idx}",
                            "type": "function",
                            "function": {"name": "shell", "arguments": f'{{"command": "echo {idx}"}}'},
                        }],
                    }
                }],
                "usage": {"completion_tokens_details": {"reasoning_tokens": 11 if reasoning_budget_tokens > 0 else 0}},
            }
        return {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": "Final summary.",
                    "reasoning_content": "",
                }
            }],
            "usage": {"completion_tokens_details": {"reasoning_tokens": 0}},
        }

    agent._call_llm = _spy_call_llm  # type: ignore[method-assign]

    async def _cb(ev: dict[str, Any]) -> None:
        sse_events.append(ev)

    res = asyncio.run(agent.run("test adaptive", session_id="s-adapt", effort="auto", stream_cb=_cb))
    assert res.available is True
    assert res.response == "Final summary." or all(k in res.response for k in ("Worked:", "Failed:", "Tried:", "Next:"))

    # Turn 1: off (0) -> error -> Turn 2: medium (512) -> error -> Turn 3: high (1280) -> ok -> Turn 4: off (0) -> max_turns synthesis: off (0)
    assert [c["reasoning_budget_tokens"] for c in calls] == [0, EFFORT_BUDGET_MEDIUM, EFFORT_BUDGET_HIGH, 0, 0]
    assert calls[-1]["has_tools"] is False
    assert calls[-1]["enable_thinking"] is False

    # Telemetry in timings & SSE
    assert res.timings["effort_mode"] == "auto"
    assert res.timings["reasoning_tokens"] == 22
    assert len(res.timings["effort_history"]) == 4
    thinking_evs = [e for e in sse_events if e.get("type") == "thinking" and "effort_tier" in e]
    assert [e["budget_cap"] for e in thinking_evs] == [0, EFFORT_BUDGET_MEDIUM, EFFORT_BUDGET_HIGH, 0]

    # Telemetry persisted in agent_checkpoints.sqlite
    with sqlite3.connect(str(db_path)) as conn:
        row = conn.execute(
            "SELECT effort_tier, budget_cap, reasoning_tokens FROM agent_checkpoints WHERE run_id = ?",
            (res.run_id,),
        ).fetchone()
        assert row is not None
        assert row[0] == "off"
        assert row[1] == 0
        assert row[2] == 22


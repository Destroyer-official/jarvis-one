"""Tests for Gap #1: Leaner Planner Prompt (recalled_chars cap) + Bounded Single-Step ReAct Fallback."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from jarvis_one.platform.events import EventBus
from jarvis_one.platform.orchestrator import _PINNED_UNIVERSAL_TOOLS, WorklistOrchestrator
from jarvis_one.platform.plugin import FunctionPlugin, PluginContext, ToolSpec
from jarvis_one.platform.registry import PluginRegistry


def _make_react_harness(tmp_path: Path, models) -> WorklistOrchestrator:
    reg = PluginRegistry(PluginContext(settings={}, events=EventBus()))

    async def ping(**kwargs) -> dict:
        return {"ok": True, "echo": kwargs.get("msg", "pong")}

    async def danger(**kwargs) -> dict:
        return {"ok": True, "executed": True}

    reg.register(
        FunctionPlugin(
            "react_test",
            [
                ToolSpec(
                    name="test.ping",
                    description="Echo a message.",
                    category="test",
                    safety="safe",
                    parameters={
                        "type": "object",
                        "properties": {"msg": {"type": "string"}},
                    },
                    handler=ping,
                ),
                ToolSpec(
                    name="test.danger",
                    description="Dangerous test tool.",
                    category="test",
                    safety="dangerous",
                    parameters={"type": "object", "properties": {}},
                    handler=danger,
                ),
            ],
        )
    )
    orch = WorklistOrchestrator(
        registry=reg,
        models=models,
        settings={},
        checkpoint_dir=tmp_path / "ckpt",
    )
    orch._core_context_block = lambda *_: ""  # type: ignore[method-assign]
    orch._recent_history_messages = lambda *args, **kwargs: []  # type: ignore[method-assign]
    orch._last_run_summary_block = lambda *_: ""  # type: ignore[method-assign]
    return orch


def test_pinned_tools_and_static_prefix_byte_identical(tmp_path: Path) -> None:
    orch = _make_react_harness(tmp_path, models=None)
    assert len(_PINNED_UNIVERSAL_TOOLS) == 7
    menu = [
        {
            "name": name,
            "description": f"Tool {name}.",
            "safety": "safe",
            "parameters": {"type": "object", "properties": {"target": {"type": "string"}}},
        }
        for name in _PINNED_UNIVERSAL_TOOLS
    ]
    sys_a, _ = orch._build_planner_prompt("check status", menu, "ctx-a", 4)
    sys_b, _ = orch._build_planner_prompt("open notepad", menu, "ctx-b", 8)
    assert sys_a == sys_b
    for name in _PINNED_UNIVERSAL_TOOLS:
        assert name in sys_a


def test_recalled_chars_capped_at_600_on_action_tasks(tmp_path: Path) -> None:
    long_recall = "R" * 1500
    captured_prompts: list[str] = []

    class _Models:
        async def generate(self, prompt, **kwargs):
            captured_prompts.append(str(prompt))
            return {
                "backend": "stub",
                "model": "stub-m",
                "content": json.dumps(
                    {
                        "intent": "action",
                        "goal_summary": "ping",
                        "steps": [{"title": "Ping", "tool": "test.ping", "arguments": {"msg": "hi"}}],
                    }
                ),
            }

    orch = _make_react_harness(tmp_path, models=_Models())
    orch._recall_context = lambda *_: long_recall  # type: ignore[method-assign]

    run = asyncio.run(
        orch.run("run a quick ping check on the system", session_id="s-cap", persist_memory=False)
    )

    assert run.blackboard["xray"]["recalled_chars"] <= 600
    assert run.blackboard["xray"]["recalled_chars"] == 600
    assert captured_prompts
    assert ("R" * 601) not in captured_prompts[0]


def test_zero_step_planner_falls_back_to_bounded_react_loop(tmp_path: Path) -> None:
    calls: list[dict] = []

    class _Models:
        async def generate(self, prompt, *, system=None, **kwargs):
            calls.append({"prompt": str(prompt), "system": str(system or ""), "kwargs": kwargs})
            # Call 1 (primary _plan) & Call 2 (gguf-lfm fallback _plan): return 0 steps
            if len(calls) <= 2:
                return {
                    "backend": "gguf-lfm" if len(calls) == 2 else "stub",
                    "model": "m",
                    "content": json.dumps({"intent": "action", "goal_summary": "ping", "steps": []}),
                }
            # Call 3 (ReAct turn 1): emit 1 validated tool call
            if len(calls) == 3:
                return {
                    "backend": "stub",
                    "model": "m",
                    "content": json.dumps(
                        {
                            "action": "tool",
                            "title": "Run ping",
                            "tool": "test.ping",
                            "arguments": {"msg": "react-ok"},
                        }
                    ),
                }
            # Call 4 (ReAct turn 2): after observing tool output, return done
            return {
                "backend": "stub",
                "model": "m",
                "content": json.dumps(
                    {
                        "action": "done",
                        "final_answer": "Observed ping echo: react-ok.",
                    }
                ),
            }

    orch = _make_react_harness(tmp_path, models=_Models())
    orch._recall_context = lambda *_: ""  # type: ignore[method-assign]

    run = asyncio.run(
        orch.run("check and inspect ping status", session_id="s-react", persist_memory=False)
    )

    assert len(calls) == 4
    assert "react-ok" in calls[3]["prompt"]
    assert run.status == "completed"
    assert run.blackboard.get("react_fallback") is True
    assert len(run.steps) == 1
    assert run.steps[0].tool == "test.ping"
    assert run.steps[0].status == "done"
    assert run.final_answer == "Observed ping echo: react-ok."


def test_react_fallback_terminates_at_max_5_turns(tmp_path: Path) -> None:
    react_turns = 0

    class _LoopingModels:
        async def generate(self, prompt, *, system=None, **kwargs):
            nonlocal react_turns
            if "bounded single-step ReAct mode" in str(system or ""):
                react_turns += 1
                return {
                    "backend": "stub",
                    "model": "m",
                    "content": json.dumps(
                        {
                            "action": "tool",
                            "title": f"Ping #{react_turns}",
                            "tool": "test.ping",
                            "arguments": {"msg": f"t{react_turns}"},
                        }
                    ),
                }
            return {
                "backend": "stub",
                "model": "m",
                "content": json.dumps({"intent": "action", "goal_summary": "loop", "steps": []}),
            }

    orch = _make_react_harness(tmp_path, models=_LoopingModels())
    orch._recall_context = lambda *_: ""  # type: ignore[method-assign]

    run = asyncio.run(
        orch.run("check and inspect status repeatedly", session_id="s-cap5", persist_memory=False)
    )

    assert react_turns == 5
    assert len(run.steps) == 5
    assert run.status == "completed"


def test_react_fallback_enforces_policy_and_approval_guards(tmp_path: Path) -> None:
    class _DangerModels:
        async def generate(self, prompt, *, system=None, **kwargs):
            if "bounded single-step ReAct mode" in str(system or ""):
                return {
                    "backend": "stub",
                    "model": "m",
                    "content": json.dumps(
                        {
                            "action": "tool",
                            "title": "Run dangerous",
                            "tool": "test.danger",
                            "arguments": {},
                        }
                    ),
                }
            return {
                "backend": "stub",
                "model": "m",
                "content": json.dumps({"intent": "action", "goal_summary": "danger", "steps": []}),
            }

    orch = _make_react_harness(tmp_path, models=_DangerModels())
    orch._recall_context = lambda *_: ""  # type: ignore[method-assign]

    run = asyncio.run(
        orch.run(
            "run dangerous action now",
            session_id="s-guard",
            approved_dangerous=False,
            persist_memory=False,
        )
    )

    assert run.status == "awaiting_approval"
    assert len(run.steps) == 1
    assert run.steps[0].tool == "test.danger"
    assert run.steps[0].status == "awaiting_approval"

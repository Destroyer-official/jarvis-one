"""Targeted unit tests for v1.1.1 hotfixes (RAM threshold, T08 pronoun, T05 Hinglish/conceptual, T15 fidelity)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from jarvis_one.gateway import routes
from jarvis_one.gateway.routes_parts.chat_helpers import (
    _is_conceptual_definition_query,
    _needs_repository_evidence,
)
from jarvis_one.gateway.routes_parts.request_models import ChatRequest
from jarvis_one.platform.model_router import ModelRouter
from jarvis_one.platform.orchestrator import WorklistOrchestrator


def test_ram_pressure_threshold_tuned_to_85():
    assert ModelRouter._RAM_PRESSURE_PERCENT == 85.0
    assert "gguf-lfm" in ModelRouter._PROTECTED_RESIDENT_MODELS
    assert "embedder" in ModelRouter._LIGHTWEIGHT_MODELS


def test_t08_negation_pronoun_resolves_prior_app():
    orch = WorklistOrchestrator()
    orch.catalog = lambda: [
        {"name": "system.apps_installed", "safety": "safe", "description": "list apps", "parameters": {}},
        {"name": "system.package_uninstall", "safety": "dangerous", "description": "uninstall", "parameters": {}},
    ]
    mode, _title, steps, backend, model, _err = asyncio.run(
        orch._plan(
            goal="don't uninstall Brave, just tell me if it is installed",
            session_id="v111-t08",
            backend=None,
            max_steps=5,
            forbidden_tools=("system.package_uninstall",),
        )
    )
    assert mode == "action"
    assert backend == "deterministic"
    assert model == "inventory"
    assert len(steps) == 1
    assert steps[0].tool == "system.apps_installed"
    assert steps[0].arguments["query"].casefold() == "brave"


def test_t05_conceptual_git_skips_repo_and_adds_hinglish_hint(monkeypatch):
    msg = "bhai Git branch kya hota hai, 2 line mein batao"
    assert _is_conceptual_definition_query(msg) is True
    assert _needs_repository_evidence(msg) is False
    # Real local-repo questions still trigger repository evidence
    assert _needs_repository_evidence("which file implements WorklistOrchestrator in this repo?") is True

    captured: dict[str, Any] = {}

    class _FakeRouter:
        async def chat(self, messages, **kwargs):
            captured["messages"] = messages
            captured["system"] = kwargs.get("system")
            return {"content": "Git branch ek alag copy hoti hai.", "backend": "gguf-lfm", "model": "gguf-lfm", "available": True}

    monkeypatch.setattr(routes, "get_models", lambda: _FakeRouter())
    monkeypatch.setattr(routes, "get_memory", lambda: None)
    req = ChatRequest(session_id="v111-t05", message=msg, mode="chat")
    out = asyncio.run(routes._generate_chat(req, context=""))
    assert out["available"] is True
    user_tail = captured["messages"][-1]["content"]
    assert "[Reply in natural Roman Hinglish.]" in user_tail
    assert "VERIFIED LOCAL CODEGRAPH" not in user_tail


def test_t15_codeact_prompt_preserves_json_keys_and_prefixes():
    src = Path(__file__).resolve().parents[2] / "src" / "jarvis_one" / "platform" / "orchestrator_parts" / "domain_fast_planners.py"
    text = src.read_text(encoding="utf-8")
    assert "Preserve exact requested JSON key names and string prefixes verbatim." in text

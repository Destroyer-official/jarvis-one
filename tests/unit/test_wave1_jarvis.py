"""Unit tests for Wave 1 JARVIS-level upgrades."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from jarvis_one.platform.gepa_evaluator import GEPAEvaluator
from jarvis_one.platform.memory_api import MemoryAPI
from jarvis_one.platform.orchestrator import WorklistOrchestrator
from jarvis_one.platform.skill_loop import _slugify
from jarvis_one.platform.sleep_compute import SleepTimeCompute
from jarvis_one.plugins.automation_desktop.plugin import DesktopAutomationPlugin


def test_skill_slug_strips_windows_paths_and_stopwords():
    raw = r"Create a python script at D:\code\Side_projects\ai\artifacts\agent_e2e\calc2.py that prints 17 * 23"
    slug = _slugify(raw)
    assert "d_code" not in slug
    assert not slug.endswith("_a")
    assert slug.startswith("create_python_script")
    assert len(slug) <= 48


def test_reflexion_deduplicates_identical_tool_and_rule(tmp_path: Path):
    mem = MemoryAPI(settings={"memory": {"persist_directory": str(tmp_path / "mem")}})
    assert mem.record_reflexion("r1", "write file", "system.file_write", "IsADirectoryError", "Avoid writing to a dir")
    assert mem.record_reflexion("r2", "write file", "system.file_write", "IsADirectoryError", "  avoid   writing to a DIR ")
    rows = mem.recall_reflexions("", top_k=10)
    assert len(rows) == 1
    assert rows[0]["run_id"] == "r2"


def test_sleep_compute_deduplicates_reflexions_and_chains(tmp_path: Path):
    class _FakeMem:
        class _Sem:
            @staticmethod
            def get_facts():
                return [{"category": "user", "key": "lang", "value": "Python"}]

        semantic = _Sem()

        @staticmethod
        def recall_procedures(q, top_k=6):
            return [{"name": "build", "tool_chain": ["system.file_write", "system.file_write", "system.shell"]}]

        @staticmethod
        def recall_reflexions(q, top_k=6):
            return [
                {"tool": "system.shell", "rule": "Escape backslashes"},
                {"tool": "system.shell", "rule": "escape backslashes"},
                {"tool": "whatsapp.send", "rule": "Verify path exists"},
            ]

    sc = SleepTimeCompute(db_path=tmp_path / "brief.sqlite")
    res = sc.compile_deterministic(_FakeMem())
    assert res["available"] is True
    assert "system.file_write -> system.shell" in res["brief"]
    assert res["brief"].lower().count("escape backslashes") == 1
    assert "Verify path exists" in res["brief"]


def test_planner_injects_dynamic_tool_enum_schema(tmp_path: Path):
    captured: dict[str, Any] = {}

    class _FakeModels:
        async def generate(self, prompt, *, system="", json_schema=None, **kwargs):
            captured["schema"] = json_schema
            return {
                "content": '{"intent":"action","goal_summary":"list files","steps":[{"title":"List","tool":"system.files","arguments":{"folder":"desktop"}}]}',
                "backend": "fake",
                "model": "fake",
            }

    class _FakeRegistry:
        tools = {}

    orch = WorklistOrchestrator(
        models=_FakeModels(),
        registry=_FakeRegistry(),
        checkpoint_dir=tmp_path / "ck",
    )
    orch.catalog = lambda: [  # type: ignore[method-assign]
        {"name": "system.files", "description": "list files", "category": "files", "safety": "safe", "parameters": {}},
        {"name": "system.time", "description": "get time", "category": "system", "safety": "safe", "parameters": {}},
    ]

    asyncio.run(orch._plan(goal="list files on desktop", session_id="s1", backend="fake", max_steps=4))
    tool_prop = captured["schema"]["properties"]["steps"]["items"]["properties"]["tool"]
    assert "enum" in tool_prop
    assert set(tool_prop["enum"]) == {"system.files", "system.time"}


def test_ui_action_validates_inputs(tmp_path: Path):
    from jarvis_one.platform.events import EventBus
    from jarvis_one.platform.plugin import PluginContext

    ctx = PluginContext(
        settings={"automation_desktop": {"enabled": True, "screenshot_dir": str(tmp_path)}},
        events=EventBus(),
    )
    plugin = DesktopAutomationPlugin()
    asyncio.run(plugin.setup(ctx))
    assert any(t.name == "automation.ui_action" for t in plugin.tools())
    res_bad_op = asyncio.run(plugin._tool_ui_action(action="destroy", name="OK"))
    if res_bad_op.get("available"):
        assert res_bad_op["ok"] is False
        assert "unsupported" in res_bad_op["reason"]
    res_no_sel = asyncio.run(plugin._tool_ui_action(action="click"))
    if res_no_sel.get("available"):
        assert res_no_sel["ok"] is False
        assert "selector" in res_no_sel["reason"]


def test_gepa_evaluator_records_pareto_run(tmp_path: Path):
    ev = GEPAEvaluator(db_path=tmp_path / "gepa.sqlite")
    res = ev.evaluate(label="unit-baseline")
    assert res["ok"] is True
    assert res["cases_count"] >= 10
    assert res["is_pareto_improvement"] is True
    status = ev.get_status()
    assert status["run_count"] == 1
    assert status["latest"]["label"] == "unit-baseline"


def test_audit_plugins_matches_aliased_test_files():
    from jarvis_one.platform.plugin_forge import audit_plugins

    repo = Path(__file__).resolve().parents[2]
    res = audit_plugins(
        plugins_dir=repo / "src" / "jarvis_one" / "plugins",
        config_path=repo / "configs" / "plugins.yaml",
        tests_dir=repo / "tests" / "unit",
    )
    assert res["plugin_count"] >= 26
    assert res["missing_tests"] == []


def test_step_preconditions_and_post_outcome_verifier(tmp_path: Path):
    from jarvis_one.platform.orchestrator import WorklistStep

    orch = WorklistOrchestrator(checkpoint_dir=tmp_path / "ck")
    by_name = {
        "system.shell": {"parameters": {"required": []}},
        "system.file_write": {"parameters": {"required": ["path", "content"]}},
    }
    bad_shell = WorklistStep(id=1, title="empty shell", tool="system.shell", arguments={})
    assert "precondition" in (orch._verify_step_preconditions(bad_shell, by_name) or "")
    missing_arg = WorklistStep(id=2, title="write", tool="system.file_write", arguments={"path": str(tmp_path / "x.txt")})
    assert "content" in (orch._verify_step_preconditions(missing_arg, by_name) or "")
    ghost_file = WorklistStep(id=3, title="write", tool="system.file_write", arguments={"path": str(tmp_path / "missing.txt"), "content": "hi"})
    assert "post-check" in (orch._verify_step_outcome(ghost_file, {"ok": True, "path": str(tmp_path / "missing.txt")}) or "")
    real_file = tmp_path / "ok.txt"
    real_file.write_text("hi", encoding="utf-8")
    ok_step = WorklistStep(id=4, title="write", tool="system.file_write", arguments={"path": str(real_file), "content": "hi"})
    assert orch._verify_step_outcome(ok_step, {"ok": True, "path": str(real_file)}) is None


def test_subworker_delegation_scopes_tools_and_validates_role(tmp_path: Path):
    captured: dict[str, Any] = {}

    class _FakeModels:
        async def generate(self, prompt, *, system="", json_schema=None, **kwargs):
            captured["schema"] = json_schema
            return {
                "content": '{"intent":"chat","goal_summary":"checked","steps":[]}',
                "backend": "fake",
                "model": "fake",
            }

    orch = WorklistOrchestrator(models=_FakeModels(), checkpoint_dir=tmp_path / "ck")
    try:
        asyncio.run(orch.delegate_subworker(role="unknown", goal="test"))
        assert False, "expected ValueError"
    except ValueError:
        pass
    run = asyncio.run(orch.delegate_subworker(role="verifier", goal="check status", session_id="s1"))
    assert run.session_id == "s1:verifier"
    assert run.goal.startswith("[Verifier]")


def test_skill_sync_skips_unverified_zero_use_skills(tmp_path: Path):
    from jarvis_one.platform.semantic_router import SemanticRouter
    from jarvis_one.platform.skill_loop import SkillLoop

    sl = SkillLoop(skills_dir=tmp_path / "skills", db_path=tmp_path / "skills.sqlite")
    sl.crystallize("say_hi", "Find Desktop/a.txt and send via WhatsApp", tool_chain=["system.files", "system.apps_installed"])
    sl.crystallize("verified_skill", "Check disks cleanly", tool_chain=["system.disks", "system.info"])
    sl.record_outcome("verified_skill", success=True)
    router = SemanticRouter()
    synced = sl.sync_into_router(router, min_uses=1)
    assert synced == 1
    assert "skill:verified_skill" in router._entries
    assert "skill:say_hi" not in router._entries


def test_whatsapp_watchdog_emits_degraded_and_recovered_events():
    from jarvis_one.platform.events import EventBus
    from jarvis_one.platform.plugin import PluginContext
    from jarvis_one.plugins.whatsapp_bridge.plugin import WhatsAppBridgePlugin

    events: list[tuple[str, dict[str, Any]]] = []
    bus = EventBus()

    async def _cap(ev):
        events.append((ev.type, ev.payload))

    bus.subscribe("whatsapp.*", _cap)
    plugin = WhatsAppBridgePlugin()
    plugin._ctx = PluginContext(settings={}, events=bus)
    plugin.enabled = True
    plugin.bridge_url = "http://127.0.0.1:18082"

    asyncio.run(plugin._update_watchdog(reachable=False, error="down"))
    assert events == []
    plugin._unhealthy_since -= 65.0  # type: ignore[operator]
    asyncio.run(plugin._update_watchdog(reachable=False, error="down"))
    asyncio.run(plugin._update_watchdog(reachable=False, error="down"))
    assert [e[0] for e in events] == ["whatsapp.bridge_degraded"]
    asyncio.run(plugin._update_watchdog(reachable=True, error=None))
    assert [e[0] for e in events] == ["whatsapp.bridge_degraded", "whatsapp.bridge_recovered"]


def test_whatsapp_brave_and_status_regression_fixes(tmp_path: Path):
    import sys
    from jarvis_one.platform.orchestrator import WorklistRun, WorklistStep, _result_has_failure

    # 1) MCP JSON error inside text with is_error=False must be treated as failure
    mcp_err = {"is_error": False, "text": '{"ok": false, "error": "net::ERR_NAME_NOT_RESOLVED"}'}
    assert "ERR_NAME_NOT_RESOLVED" in (_result_has_failure(mcp_err) or "")

    # 2) system.open alias normalization (url -> target)
    orch = WorklistOrchestrator(checkpoint_dir=tmp_path / "ck")
    run = WorklistRun(run_id="r1", session_id="wa-1", goal="open brave browser", intent="action")
    step = WorklistStep(id=1, title="open", tool="system.open", arguments={"url": "https://example.com"})
    orch._prepare_step_args(run, step)
    assert step.arguments["target"] == "https://example.com"

    # 3) Fast-path for opening Brave Browser on Windows (never Playwright)
    if sys.platform == "win32":
        fp = orch._try_fast_plan(
            "open brave browser",
            {"system.open": {"name": "system.open"}, "system.shell": {"name": "system.shell"}},
        )
        assert fp is not None
        assert fp[1][0].tool in {"system.open", "system.shell"}
        assert "brave" in str(fp[1][0].arguments).lower()

    # 4) "what going in" returns real latest session run summary (not hallucinated refusal)
    prior = WorklistRun(
        run_id="prev1",
        session_id="wa-1",
        goal="open brave browser",
        intent="action",
        status="failed",
        errors=["Step 1 (system.open): target must not be empty"],
    )
    orch._save_run(prior)
    cur = WorklistRun(run_id="cur1", session_id="wa-1", goal="what going in", intent="chat")
    orch.models = object()
    ans = asyncio.run(orch._synthesize(cur, backend=None))
    assert "prev1" in ans and "open brave browser" in ans and "failed" in ans


def test_personal_name_recall_never_hallucinates_or_runs_wrong_tools(tmp_path: Path):
    from jarvis_one.platform.orchestrator import WorklistRun

    class _FakeSem:
        @staticmethod
        def get_facts():
            return [{"category": "personal", "key": "user_name", "value": "Shantanu"}]

    class _FakeMem:
        semantic = _FakeSem()

        @staticmethod
        def recall(session_id, query, top_k=4, cross_session=False):
            return []

    orch = WorklistOrchestrator(memory=_FakeMem(), checkpoint_dir=tmp_path / "ck")
    orch.models = object()

    # Underscore key `user_name` must match query `what is my name`
    ctx = orch._recall_context("wa-1", "what is my name")
    assert "Shantanu" in ctx

    # Both exact messages from live WhatsApp trace must classify as chat shortcut & answer directly
    for msg in ("what is my name", "not your i ask my name"):
        intent, _, steps, _, _, _ = asyncio.run(
            orch._plan(goal=msg, session_id="wa-1", backend=None, max_steps=6)
        )
        assert intent == "chat" and steps == [] and orch._last_plan_source == "chat-shortcut"
        run = WorklistRun(run_id="r1", session_id="wa-1", goal=msg, intent="chat")
        ans = asyncio.run(orch._synthesize(run, backend=None))
        assert ans == "Your name is Shantanu."

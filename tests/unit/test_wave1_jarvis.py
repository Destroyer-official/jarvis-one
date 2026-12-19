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

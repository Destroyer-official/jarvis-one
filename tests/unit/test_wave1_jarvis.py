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
    directory = tmp_path / "folder"
    directory.mkdir()
    directory_step = WorklistStep(id=5, title="write", tool="system.file_write", arguments={"path": str(directory), "content": "hi"})
    assert "directory" in (orch._verify_step_outcome(directory_step, {"ok": True, "path": str(directory)}) or "")
    invalid_json = tmp_path / "active_state.json"
    invalid_json.write_text("{", encoding="utf-8")
    json_step = WorklistStep(id=6, title="write", tool="system.file_write", arguments={"path": str(invalid_json), "content": "{"})
    assert "JSON is unreadable or invalid" in (
        orch._verify_step_outcome(json_step, {"ok": True, "path": str(invalid_json)}) or ""
    )


def test_missing_required_args_block_every_tool_before_invocation(tmp_path: Path):
    from jarvis_one.platform.orchestrator import WorklistRun, WorklistStep

    invoked: list[str] = []
    orch = WorklistOrchestrator(checkpoint_dir=tmp_path / "ck")
    orch.catalog = lambda: [
        {
            "name": "system.file_write",
            "parameters": {"required": ["path", "content"]},
            "safety": "safe",
        }
    ]  # type: ignore[method-assign]

    async def invoke(tool_name, args, *, approved, run=None, backend=None):
        invoked.append(tool_name)
        return {"ok": True, "path": args.get("path")}

    orch._invoke_step_with_timeout = invoke  # type: ignore[method-assign]
    run = WorklistRun(
        "empty-write",
        "test",
        "Write the report",
        steps=[
            WorklistStep(
                id=1,
                title="Write blank report",
                tool="system.file_write",
                arguments={"path": str(tmp_path / "answer.json"), "content": ""},
                safety="safe",
            )
        ],
    )

    result = asyncio.run(orch._execute_steps(run, backend=None, persist_memory=False))

    assert invoked == []
    assert result.status == "failed"
    assert "content" in (result.steps[0].error or "")


def test_requested_report_files_gate_completion_and_require_nonempty_disk_evidence(tmp_path: Path):
    from jarvis_one.platform.orchestrator import WorklistRun, WorklistStep

    async def execute(goal: str, steps: list[WorklistStep]) -> tuple[Any, list[str]]:
        synthesized: list[str] = []
        orch = WorklistOrchestrator(checkpoint_dir=tmp_path / "ck")
        orch.catalog = lambda: [
            {"name": step.tool, "parameters": {"required": []}, "safety": "safe"}
            for step in steps
        ]  # type: ignore[method-assign]

        async def invoke(tool_name, args, *, approved, run=None, backend=None):
            if tool_name == "system.file_write":
                path = Path(args["path"])
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(str(args.get("content") or ""), encoding="utf-8")
                return {"ok": True, "path": str(path)}
            return {"ok": True, "facts": [{"value": "stale recalled claim"}]}

        async def no_followup(run, *, backend):
            return []

        async def synthesize(run, *, backend):
            synthesized.append("called")
            return "The report is complete."

        orch._invoke_step_with_timeout = invoke  # type: ignore[method-assign]
        orch._maybe_plan_followup = no_followup  # type: ignore[method-assign]
        orch._synthesize = synthesize  # type: ignore[method-assign]
        run = WorklistRun("report-run", "test", goal, steps=steps)
        return await orch._execute_steps(run, backend=None, persist_memory=False), synthesized

    goal = "Use multiple sources to prepare a report and save report.html and report.md."
    missing, synthesized = asyncio.run(
        execute(
            goal,
            [WorklistStep(id=1, title="Recall old fact", tool="memory.recall", arguments={"query": "source"})],
        )
    )
    assert missing.status == "failed"
    assert "report.html" in missing.final_answer and "report.md" in missing.final_answer
    assert synthesized == []

    completed, synthesized = asyncio.run(
        execute(
            goal,
            [
                WorklistStep(
                    id=index,
                    title="Write report",
                    tool="system.file_write",
                    arguments={"path": str(tmp_path / filename), "content": "<p>Verified output</p>"},
                )
                for index, filename in enumerate(("report.html", "report.md"), start=1)
            ],
        )
    )
    assert completed.status == "completed"
    assert synthesized == ["called"]

    unchanged_output = tmp_path / "report.html"
    no_op_run = WorklistRun(
        "no-op-report",
        "test",
        goal,
        steps=[
            WorklistStep(
                id=1,
                title="Write report",
                tool="system.file_write",
                arguments={"path": str(unchanged_output), "content": "<p>Not the disk content</p>"},
                status="done",
                result={"ok": True, "path": str(unchanged_output)},
            ),
        ],
    )
    verifier = WorklistOrchestrator(checkpoint_dir=tmp_path / "verify")
    assert verifier._missing_requested_output_files(no_op_run) == ["report.html", "report.md"]

    empty, _ = asyncio.run(
        execute(
            goal,
            [
                WorklistStep(
                    id=index,
                    title="Write report",
                    tool="system.file_write",
                    arguments={"path": str(tmp_path / filename), "content": ""},
                )
                for index, filename in enumerate(("report.html", "report.md"), start=1)
            ],
        )
    )
    assert empty.status == "failed"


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


def test_real_brain_core_context_pinned_tools_and_app_resolver(tmp_path: Path):
    import sys
    from jarvis_one.platform.app_resolver import AppResolver, ResolvedApp, normalize_app_query
    from jarvis_one.platform.orchestrator import WorklistRun, WorklistStep, _result_has_failure

    # 1) MCP JSON error inside text with is_error=False must be treated as failure
    mcp_err = {"is_error": False, "text": '{"ok": false, "error": "net::ERR_NAME_NOT_RESOLVED"}'}
    assert "ERR_NAME_NOT_RESOLVED" in (_result_has_failure(mcp_err) or "")

    # 2) AppResolver noise stripping + fuzzy ranking
    q_norm, _ = normalize_app_query("fire up my brave web browser")
    assert q_norm == "brave"
    res = AppResolver()
    res._entries = [
        ResolvedApp(name="Brave", target=r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe", kind="exe", source="registry"),
        ResolvedApp(name="Calculator", target=r"shell:AppsFolder\Microsoft.WindowsCalculator_8wekyb3d8bbwe!App", kind="uwp", source="uwp"),
    ]
    res._indexed_at = 1e18
    r_brave = res.resolve("fire up my brave web browser")
    assert r_brave is not None and r_brave.name == "Brave"
    r_calc = res.resolve("launch windows calculator")
    assert r_calc is not None and r_calc.name == "Calculator" and r_calc.kind == "uwp"

    # 3) Pinned 7 universal core tools never hidden by keyword pruning (<=10 total)
    class _FakeSem:
        @staticmethod
        def get_facts():
            return [{"category": "personal", "key": "user_name", "value": "Shantanu"}]

    class _FakeMem:
        semantic = _FakeSem()

        @staticmethod
        def recall(session_id, query, top_k=4, cross_session=False):
            return []

        @staticmethod
        def recent_turns(session_id, limit=6):
            return [{"user_input": "open x", "assistant_response": "Failed.\nSteps:\n1. [failed] junk"}]

    orch = WorklistOrchestrator(memory=_FakeMem(), checkpoint_dir=tmp_path / "ck")
    orch.catalog = lambda: [  # type: ignore[method-assign]
        {"name": n, "description": n, "category": "general", "safety": "safe", "parameters": {}}
        for n in (
            "memory.recall", "system.open", "system.shell", "exec_python",
            "automation.ui_tree", "automation.ui_action", "research.deep_run",
            "system.disks", "system.processes", "system.info", "system.time", "system.logs",
        )
    ]
    menu = orch.select_tool_menu("completely weird phrasing blah")
    names = {t["name"] for t in menu}
    assert len(menu) <= 10
    for req in ("memory.recall", "system.open", "system.shell", "exec_python", "automation.ui_tree", "automation.ui_action", "research.deep_run"):
        assert req in names

    # 4) Cache-safe Core Context normalizes underscore keys, respects external WA privacy & strips Steps dumps
    ctx = orch._core_context_block("web-1")
    assert "User Name: Shantanu" in ctx
    hist = orch._recent_history_messages("web-1", limit=4)
    assert all("Steps:" not in m["content"] for m in hist)
    orch_ext = WorklistOrchestrator(memory=_FakeMem(), settings={"whatsapp": {"owner_full_control": False}}, checkpoint_dir=tmp_path / "ck2")
    assert orch_ext._core_context_block("whatsapp:external") == ""

    # 5) Byte-identical static Token-0 system prompt across different requests
    s1, p1 = orch._build_planner_prompt("who am i?", menu, ctx, 6)
    s2, p2 = orch._build_planner_prompt("launch calculator", menu, ctx, 6)
    assert s1 == s2
    assert "Direct-Answer Rule" in s1
    assert "Explicit-Path Rule" in s1
    assert "File-Processing Rule" in s1
    assert "Test-Execution Rule" in s1
    assert "never call pytest.main()" in s1
    assert "Database Rule" in s1
    assert "Unknown-CLI Rule" in s1
    assert "User Name: Shantanu" in p1

    # 6) Last Run Summary captures recent failure for dynamic tail injection
    prior = WorklistRun(
        run_id="prev1",
        session_id="wa-1",
        goal="open x",
        intent="action",
        status="failed",
        errors=["Step 1 (system.open): target must not be empty"],
    )
    orch._save_run(prior)
    tail = orch._last_run_summary_block("wa-1", exclude_run_id="cur1")
    assert "open x" in tail and "failed" in tail and "target must not be empty" in tail

    # 7) system.open alias normalization (url -> target)
    step = WorklistStep(id=1, title="open", tool="system.open", arguments={"url": "https://example.com"})
    orch._prepare_step_args(prior, step)
    assert step.arguments["target"] == "https://example.com"

    # 8) Verify live Windows AppResolver finds real Brave + Calculator
    if sys.platform == "win32":
        from jarvis_one.platform.app_resolver import get_app_resolver

        live_brave = get_app_resolver().resolve("fire up my brave web browser")
        live_calc = get_app_resolver().resolve("launch windows calculator")
        assert live_brave is not None and "brave" in live_brave.name.lower()
        assert live_calc is not None and "calc" in live_calc.name.lower()

"""Tests for Phase 1-4 autonomous execution, memory layers, and self-improvement."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from jarvis_one.memory.semantic_store import SemanticStore
from jarvis_one.platform import plugin_forge as forge_ops
from jarvis_one.platform import system_ops
from jarvis_one.platform.chat_backends import ChatBackendRegistry
from jarvis_one.platform.events import EventBus
from jarvis_one.platform.memory_api import MemoryAPI
from jarvis_one.platform.model_router import ModelRouter
from jarvis_one.platform.orchestrator import WorklistOrchestrator
from jarvis_one.platform.plugin import FunctionPlugin, PluginContext, ToolSpec
from jarvis_one.platform.registry import PluginRegistry
from jarvis_one.plugins.system_os import plugin as system_plugin_mod
from jarvis_one.plugins.system_os.plugin import SystemOSPlugin
from jarvis_one.plugins.system_scheduler.plugin import SystemSchedulerPlugin
from tests.unit.test_orchestrator_and_routing import _FakeNamedBackend


def test_fast_path_sqlite_checkpoint_execution_audit_and_auto_undo(tmp_path: Path, monkeypatch) -> None:
    events = EventBus()
    target_file = tmp_path / "notes.txt"
    target_file.write_text("original-v1", encoding="utf-8")
    created_file = tmp_path / "created.txt"

    async def fake_disks():
        return {"ok": True, "disks": [{"mount": "C:", "free_gb": 120}]}

    async def fake_write(path: str = "", content: str = "", approved: bool = False):
        p = Path(path)
        p.write_text(content, encoding="utf-8")
        return {"ok": True, "path": str(p)}

    plugin = FunctionPlugin(
        "bp_test",
        tools=[
            ToolSpec("system.disks", "Disk usage", fake_disks, safety="safe", category="system"),
            ToolSpec("system.file_write", "Write file", fake_write, safety="caution", category="system"),
        ],
    )
    reg = PluginRegistry(PluginContext(settings={}, events=events))
    reg.register(plugin)

    planner_calls = 0

    def _responder(name, prompt, json_schema):
        nonlocal planner_calls
        props = (json_schema or {}).get("properties") or {}
        if "steps" in props:
            planner_calls += 1
            payload = {
                "intent": "action",
                "goal_summary": "Overwrite notes and create file",
                "steps": [
                    {"title": "Overwrite", "tool": "system.file_write", "arguments": {"path": str(target_file), "content": "updated-v2"}},
                    {"title": "Create", "tool": "system.file_write", "arguments": {"path": str(created_file), "content": "new"}},
                ],
            }
            return {"backend": name, "model": "stub", "content": json.dumps(payload), "parsed": payload}
        return {"backend": name, "model": "stub", "content": "Done."}

    backend_reg = ChatBackendRegistry()
    backend_reg.register(_FakeNamedBackend("stub", responder=_responder))
    models = ModelRouter({"model_backends": {"default": "stub"}}, registry=backend_reg)
    cp_dir = tmp_path / "cp"
    orch = WorklistOrchestrator(
        settings={"orchestrator": {"delete_only_approval": True}},
        registry=reg,
        models=models,
        events=events,
        checkpoint_dir=cp_dir,
    )

    # 1. Deterministic 0 ms fast-path does NOT call planner LLM (`planner_calls` stays 0).
    fast_run = asyncio.run(orch.run("check my disk space", session_id="s-fast"))
    assert fast_run.status == "completed"
    assert fast_run.backend_used == "deterministic"
    assert planner_calls == 0

    # 2. SQLite checkpoint + execution audit persist even if JSON checkpoint is removed.
    monkeypatch.setattr(system_ops, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(system_ops, "trash_path", lambda p, **kw: (Path(p).unlink(missing_ok=True) or {"available": True, "ok": True}))
    write_run = asyncio.run(orch.run("write both test files", session_id="s-write"))
    assert write_run.status == "completed"
    assert target_file.read_text(encoding="utf-8") == "updated-v2"
    assert created_file.is_file()

    (cp_dir / f"{write_run.run_id}.json").unlink()
    orch._runs.clear()
    reloaded = orch.get_run(write_run.run_id)
    assert reloaded is not None
    assert reloaded.run_id == write_run.run_id
    audits = orch.list_execution_audit(limit=10)
    assert any(a["run_id"] == write_run.run_id and a["tool"] == "system.file_write" for a in audits)

    # 3. Auto-undo restores original bytes and removes newly created file.
    undone = system_ops.undo_run_edits(write_run.run_id, undo_dir=cp_dir / "undo", home=tmp_path)
    assert undone["ok"] is True
    assert target_file.read_text(encoding="utf-8") == "original-v1"
    assert not created_file.exists()


def test_shell_delete_defense_and_safe_delete_prompt(tmp_path: Path, monkeypatch) -> None:
    plugin = SystemOSPlugin()
    asyncio.run(
        plugin.setup(
            PluginContext(
                settings={
                    "system_os": {
                        "enabled": True,
                        "require_approval": False,
                        "require_delete_approval": True,
                        "audit_log": str(tmp_path / "sys_audit.jsonl"),
                    }
                },
                events=EventBus(),
            )
        )
    )
    plugin.run_factory = lambda argv, **kw: SimpleNamespace(returncode=0, stdout="ok", stderr="")

    # Safe shell runs with zero approval when require_approval=False.
    ok_res = asyncio.run(plugin._tool_shell(command="echo hello", approved=False))
    assert ok_res["allowed"] is True

    # Delete shell command is STILL refused without approved=True even when require_approval=False.
    blocked_res = asyncio.run(plugin._tool_shell(command="Remove-Item foo.txt", approved=False))
    assert blocked_res["allowed"] is False
    assert blocked_res["decision"] == "approval_required"

    # safe_delete defaults to No on empty/"n" and trashes on "y".
    f = tmp_path / "victim.txt"
    f.write_text("bye", encoding="utf-8")
    monkeypatch.setattr(system_ops, "REPO_ROOT", tmp_path)
    trashed = []
    monkeypatch.setattr(system_ops, "trash_path", lambda p, **kw: (trashed.append(p) or {"available": True, "ok": True}))
    assert system_ops.safe_delete(str(f), confirm_fn=lambda _: "", home=tmp_path)["cancelled"] is True
    assert trashed == []
    assert system_ops.safe_delete(str(f), confirm_fn=lambda _: "y", home=tmp_path)["deleted"] is True
    assert len(trashed) == 1


def test_semantic_temporal_history_procedural_reflexion_and_downrank(
    tmp_path: Path,
) -> None:
    store = SemanticStore(db_path=str(tmp_path / "sem.sqlite"))
    assert store.add_fact("user", "editor", "VSCode")
    assert store.add_fact("user", "editor", "Cursor")
    active = store.get_facts("user")
    assert active[0]["value"] == "Cursor"
    assert active[0]["valid_from"]
    hist = store.get_fact_history("user", "editor")
    assert len(hist) == 1 and hist[0]["value"] == "VSCode" and hist[0]["superseded_at"]

    mem = MemoryAPI(
        settings={
            "memory": {
                "persist_directory": str(tmp_path / "mem"),
                "embedding_model": str(tmp_path / "no-embed"),
                "allow_model_download": False,
            }
        }
    )
    mem.remember("s1", "deploy widget script", "widget failed", metadata={"status": "failed"})
    mem.remember("s2", "deploy widget script cleanly", "widget succeeded", metadata={"status": "completed"})
    mem.record_procedure("deploy_widget", "deploy widget script", "run test then push", tool_chain=["system.shell"], session_id="s2")
    mem.record_reflexion("run-1", "deploy widget", "system.shell", "PermissionError", "Avoid rm without -Confirm:$false", session_id="s2")

    cross = mem.recall("s2", "widget", top_k=6, cross_session=True)
    episodic = [m for m in cross if m.tier == "episodic"]
    assert episodic[0].metadata.get("status") == "completed"
    proc_items = [m for m in cross if m.tier == "procedural"]
    assert len(proc_items) >= 2

    # Isolation guard: cross_session=False does not leak s2 procedures into s1.
    isolated = mem.recall("s1", "widget", top_k=6, cross_session=False)
    assert all(m.session_id == "s1" for m in isolated)

    idle = mem.consolidate_all(limit_sessions=5)
    assert idle["ok"] is True and idle["sessions"] >= 2


def test_forge_regression_gate_rolls_back_failing_test_and_scheduler_idle(tmp_path: Path) -> None:
    plugins_dir = tmp_path / "plugins"
    tests_dir = tmp_path / "tests"
    pkg = plugins_dir / "demo_custom"
    pkg.mkdir(parents=True)
    tests_dir.mkdir(parents=True)

    good_code = '''from jarvis_one.platform.plugin import JarvisPlugin, ToolSpec

class DemoCustomPlugin(JarvisPlugin):
    name = "demo_custom"
    version = "1.0.0"
    def tools(self):
        return [ToolSpec("demo_custom.ping", "Ping", self._ping, safety="safe")]
    async def _ping(self):
        return {"ok": True}
'''
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "plugin.py").write_text(good_code, encoding="utf-8")
    (tests_dir / "test_demo_custom_plugin.py").write_text("def test_fail():\n    assert False\n", encoding="utf-8")

    # Even if code compiles/validates, failing regression test must roll back plugin.py.
    new_code = good_code.replace('"ok": True', '"ok": "v2"')
    res = forge_ops.upgrade_plugin(
        "demo_custom",
        plugins_dir=plugins_dir,
        tests_dir=tests_dir,
        code=new_code,
        run_tests=True,
    )
    assert res["ok"] is False and res["rolled_back"] is True
    assert '"ok": True' in (pkg / "plugin.py").read_text(encoding="utf-8")

    # Scheduler idle maintenance consolidates memory cleanly.
    mem = MemoryAPI(
        settings={
            "memory": {
                "persist_directory": str(tmp_path / "sched_mem"),
                "embedding_model": str(tmp_path / "no-embed"),
                "allow_model_download": False,
            }
        }
    )
    mem.remember("s-idle", "my favorite color is blue", "Noted.")
    sched = SystemSchedulerPlugin()
    asyncio.run(sched.setup(PluginContext(settings={"system_scheduler": {"enabled": False}}, memory=mem, events=EventBus())))
    maint = asyncio.run(sched._tool_idle_maintenance(limit_sessions=5))
    assert maint["ok"] is True and maint["consolidated"]["sessions"] == 1


def test_sqlite_audit_git_patch_lint_trajectory_tuning_and_hotkey_bar(tmp_path: Path, monkeypatch) -> None:
    import httpx
    from fastapi.testclient import TestClient

    from jarvis_one.cli.main import build_parser
    from jarvis_one.desktop.hotkey_bar import dispatch_goal, trigger_kill_all
    from jarvis_one.gateway.app import app
    from jarvis_one.platform.auditlog import SecurityAuditLog

    # 1. SecurityAuditLog writes both JSONL and audit.sqlite queryable records.
    audit = SecurityAuditLog(tmp_path / "logs" / "sys.jsonl")
    audit.write(tool="system.shell", decision="allowed", source="system_os", arguments={"cmd": "echo hi"}, outcome="ok")
    recent = audit.query_recent(limit=5, source="system_os")
    assert len(recent) == 1 and recent[0]["tool"] == "system.shell"

    # 2. Structured file patch + snapshot undo + Python lint check.
    monkeypatch.setattr(system_ops, "REPO_ROOT", tmp_path)
    py_file = tmp_path / "sample.py"
    py_file.write_text("x = 1\nprint(x)\n", encoding="utf-8")
    system_ops.snapshot_for_undo(str(py_file), run_id="patch-run", undo_dir=tmp_path / "undo", home=tmp_path)
    patched = system_ops.patch_text_file(str(py_file), "x = 1", "x = 42", home=tmp_path)
    assert patched["ok"] is True and "x = 42" in py_file.read_text(encoding="utf-8")
    linted = system_ops.lint_python_path(str(py_file), home=tmp_path)
    assert linted["ok"] is True and linted["files_checked"] == 1
    assert system_ops.undo_run_edits("patch-run", undo_dir=tmp_path / "undo", home=tmp_path)["ok"] is True
    assert "x = 1" in py_file.read_text(encoding="utf-8")

    # 3. Git status & diff structured read on real repo.
    from jarvis_one.platform.paths import REPO_ROOT as REAL_ROOT

    gs = system_ops.git_status_info(repo_root=REAL_ROOT)
    assert gs["ok"] is True and gs["branch"]
    assert system_ops.git_diff_info(repo_root=REAL_ROOT)["ok"] is True

    # 4. Trajectory prompt tuning + learned hints injected into orchestrator context.
    mem = MemoryAPI(
        settings={
            "memory": {
                "persist_directory": str(tmp_path / "tune_mem"),
                "embedding_model": str(tmp_path / "no-embed"),
                "allow_model_download": False,
            }
        }
    )
    mem.record_reflexion("r1", "run script", "system.shell", "SyntaxError", "Always pass argv list to system.shell", session_id="s1")
    tuned = mem.tune_from_trajectories()
    assert tuned["ok"] is True and tuned["hints_count"] == 1
    assert "Always pass argv list" in mem.get_learned_hints()[0]
    orch = WorklistOrchestrator(settings={}, memory=mem, events=EventBus(), checkpoint_dir=tmp_path / "wk")
    ctx_text = orch._recall_context("s1", "script")
    assert "[hint]" in ctx_text and "Always pass argv list" in ctx_text

    # 5. Hotkey Command Bar dispatch & Kill Switch HTTP client + CLI parser + Web UI/Routes.
    seen_paths: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        if request.url.path == "/api/agent/kill_all":
            return httpx.Response(200, json={"ok": True, "cancelled_count": 2})
        return httpx.Response(200, json={"response": "Disk ok", "status": "completed"})

    transport = httpx.MockTransport(_handler)
    assert dispatch_goal("check disk", transport=transport, token="tok")["data"]["response"] == "Disk ok"
    assert trigger_kill_all(transport=transport, token="tok")["data"]["cancelled_count"] == 2
    assert seen_paths == ["/api/chat", "/api/agent/kill_all"]
    parsed = build_parser().parse_args(["commandbar", "--url", "http://127.0.0.1:8000"])
    assert parsed.command == "commandbar"

    with TestClient(app) as client:
        assert client.get("/ui/").status_code == 200
        html = client.get("/ui/").text
        assert "kill-all-btn" in html and "fact-form" in html and "view-memory" in html
        up = client.post("/api/memory/facts", json={"category": "test_bp", "key": "k1", "value": "v1"})
        assert up.status_code == 200 and up.json()["ok"] is True
        listed = client.get("/api/memory/facts?category=test_bp")
        assert listed.status_code == 200 and any(f["key"] == "k1" for f in listed.json()["facts"])
        deleted = client.delete("/api/memory/facts/test_bp/k1")
        assert deleted.status_code == 200 and deleted.json()["ok"] is True
        killed = client.post("/api/agent/kill_all")
        assert killed.status_code == 200 and "cancelled_count" in killed.json()


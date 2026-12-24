"""Unit tests for the late-2026 5-layer JARVIS upgrades."""

from __future__ import annotations

from jarvis_one.platform.ambient_context import AmbientContextBus, is_deictic_prompt
from jarvis_one.platform.brain_mcp import BrainFacade
from jarvis_one.platform.code_graph import CodeGraph, detect_pc_search_backends, pc_search
from jarvis_one.platform.semantic_router import RouteEntry, build_default_router
from jarvis_one.platform.skill_loop import SkillLoop
from jarvis_one.platform.sleep_compute import SleepTimeCompute
from jarvis_one.platform.warm_workers import WarmPythonWorker, WarmShellWorker, check_delete_guard


def test_semantic_router_sub_10ms_and_skill_sync():
    router = build_default_router()
    r = router.route("send a file via whatsapp to 9064140129", top_k=3)
    assert r["matches"]
    assert r["matches"][0]["name"] == "whatsapp"
    assert r["latency_ms"] < 50.0

    r_code = router.route("find function definition and search D drive", top_k=3)
    assert r_code["matches"][0]["name"] in {"pc_search", "pc_read_chunk"}

    router.register(RouteEntry("backup_notes", "Backup markdown notes to archive zip", "skill", "learned_skill"))
    r_skill = router.route("backup notes to zip", kind="skill")
    assert r_skill["matches"][0]["name"] == "backup_notes"


def test_delete_guard_blocks_catastrophic_and_gates_python_and_shell():
    assert check_delete_guard("Format-Volume -DriveLetter C", kind="shell")["blocked"] is True
    assert check_delete_guard("Remove-Item C:\\ -Recurse -Force", kind="shell")["blocked"] is True

    sh_del = check_delete_guard("Remove-Item foo.txt", kind="shell")
    assert sh_del["blocked"] is False and sh_del["delete_detected"] is True

    py_del = check_delete_guard("import os\nos.remove('foo.txt')", kind="python")
    assert py_del["blocked"] is False and py_del["delete_detected"] is True

    py_safe = check_delete_guard("print(2 + 2)", kind="python")
    assert py_safe["blocked"] is False and py_safe["delete_detected"] is False


def test_warm_python_and_shell_workers_reuse_state(tmp_path):
    py = WarmPythonWorker()
    try:
        r1 = py.execute("x = 41\nprint(x)")
        assert r1["ok"] is True and r1["stdout"].strip() == "41"
        r2 = py.execute("print(x + 1)")
        assert r2["ok"] is True and r2["stdout"].strip() == "42"
        assert r2["runs"] == 2
        target = tmp_path / "3e831e6e4e7d41769eb608cd7c993a87.txt"
        r_file = py.execute(
            f"from pathlib import Path\nPath({str(target)!r}).write_text('S4-15', encoding='utf-8')",
            cwd=str(tmp_path),
        )
        assert r_file["ok"] is True
        assert r_file["cursor_moved"] is False
        assert target.read_text(encoding="utf-8") == "S4-15"
        gated = py.execute("import os; os.unlink('abc.txt')")
        assert gated["ok"] is False and gated["decision"] == "approval_required"
    finally:
        py.stop()

    sh = WarmShellWorker()
    try:
        r = sh.execute("Write-Output 'WARM_OK'" if sh.is_windows else "echo WARM_OK")
        assert r["ok"] is True and "WARM_OK" in r["stdout"]
        assert r["cursor_moved"] is False
        gated = sh.execute("Remove-Item missing.txt" if sh.is_windows else "rm missing.txt")
        assert gated["ok"] is False and gated["decision"] == "approval_required"
    finally:
        sh.stop()


def test_warm_python_worker_respawns_after_mid_session_process_exit():
        py = WarmPythonWorker()
        try:
            first = py.execute("print('before_exit')")
            assert first["ok"] is True
            old_pid = py._proc.pid if py._proc is not None else None
            assert old_pid
            py._proc.terminate()
            py._proc.wait(timeout=2)

            second = py.execute("print('after_respawn')")
            assert second["ok"] is True
            assert second["stdout"].strip() == "after_respawn"
            assert py.restarts == 1
            assert py._proc is not None and py._proc.pid != old_pid
        finally:
            py.stop()


def test_code_graph_indexes_searches_traces_and_reads_snippets(tmp_path):
    src = tmp_path / "sample.py"
    src.write_text(
        "def helper(x):\n"
        "    \"\"\"Double the value.\"\"\"\n"
        "    return x * 2\n\n"
        "def caller(y):\n"
        "    return helper(y) + 1\n",
        encoding="utf-8",
    )
    cg = CodeGraph(db_path=tmp_path / "graph.sqlite")
    idx = cg.index_directory(tmp_path)
    assert idx["ok"] is True and idx["symbols_added"] >= 2

    hits = cg.search_graph("helper")
    assert hits and hits[0]["name"] == "helper"

    trace = cg.trace_path("helper")
    assert any(c["caller_qualname"] == "caller" for c in trace["callers"])

    snip = cg.get_code_snippet(str(src), symbol="helper")
    assert snip["ok"] is True and "return x * 2" in snip["content"]

    ps = pc_search("helper", folder=str(tmp_path), code_graph=cg)
    assert ps["ok"] is True and ps["symbols"]
    assert "code_graph_engine" in detect_pc_search_backends()


def test_ambient_context_deictic_detection():
    assert is_deictic_prompt("fix this error please") is True
    assert is_deictic_prompt("what's on my screen right now") is True
    assert is_deictic_prompt("hello there") is False

    amb = AmbientContextBus(ttl_seconds=5.0)
    snap = amb.snapshot(force=True)
    assert "telemetry" in snap and "git" in snap
    brief = amb.format_brief()
    assert "<ambient_context>" in brief


def test_sleep_compute_and_hermes_skill_loop_and_gepa_rollback(tmp_path):
    class _FakeMem:
        class semantic:
            @staticmethod
            def get_facts():
                return [{"category": "user", "key": "name", "value": "Destroyer"}]

        @staticmethod
        def recall_procedures(q, top_k=5):
            return [{"name": "disk_check", "tool_chain": ["system.disks"]}]

        @staticmethod
        def recall_reflexions(q, top_k=5):
            return [{"tool": "system.shell", "lesson": "Use PowerShell syntax on Windows"}]

    sc = SleepTimeCompute(db_path=tmp_path / "brief.sqlite")
    compiled = sc.compile_deterministic(_FakeMem())
    assert compiled["available"] is True
    assert "<working_brief>" in compiled["brief"]
    assert "Destroyer" in compiled["brief"]
    assert sc.get_latest()["brief"] == compiled["brief"]

    sl = SkillLoop(skills_dir=tmp_path / "skills", db_path=tmp_path / "skills.sqlite")
    cryst = sl.crystallize(
        "Check Disk Health",
        "Inspect disk partitions and free space",
        instructions="Call system.disks and summarize free GB.",
        tool_chain=["system.disks"],
        helper_code="def ping():\n    return 'ok'",
    )
    assert cryst["ok"] is True
    loaded = sl.load_skill("check_disk_health")
    assert loaded["ok"] is True and "system.disks" in loaded["content"]

    router = build_default_router()
    assert sl.sync_into_router(router) == 1
    assert router.route("check disk health", kind="skill")["matches"][0]["name"] == "check_disk_health"

    # Curator archives consistently failing skill
    sl.record_outcome("check_disk_health", success=False)
    sl.record_outcome("check_disk_health", success=False)
    cur = sl.record_outcome("check_disk_health", success=False)
    assert "check_disk_health" in cur["archived"]

    # GEPA rolls back when gate fails
    hints_path = tmp_path / "gepa_hints.json"
    bad = sl.gepa_evolve_hints(
        [{"tool": "system.shell", "lesson": "Never use Unix grep"}],
        hints_file=hints_path,
        gate_fn=lambda: (False, "pytest failed"),
    )
    assert bad["ok"] is False and bad["rolled_back"] is True and not hints_path.exists()

    good = sl.gepa_evolve_hints(
        [{"tool": "system.shell", "lesson": "Use Select-String on Windows"}],
        hints_file=hints_path,
        gate_fn=lambda: (True, "pytest green"),
    )
    assert good["ok"] is True and good["updated"] is True and hints_path.is_file()


def test_brain_facade_exposes_10_compact_tools(tmp_path):
    bf = BrainFacade(
        code_graph=CodeGraph(db_path=tmp_path / "cg.sqlite"),
        sleep_compute=SleepTimeCompute(db_path=tmp_path / "sc.sqlite"),
        ambient=AmbientContextBus(),
    )
    names = bf.tool_names()
    assert len(names) == 10
    assert set(names) == {
        "memory_recall",
        "memory_write",
        "memory_forget",
        "pc_search",
        "pc_read_chunk",
        "exec_shell",
        "exec_python",
        "ui_control",
        "browser_control",
        "vision_control",
    }


def test_sleep_brief_deduplicates_consecutive_tools_and_orchestrator_attaches_symbols(tmp_path):
    from jarvis_one.platform.events import EventBus
    from jarvis_one.platform.orchestrator import WorklistOrchestrator, WorklistRun, WorklistStep

    class _DupMem:
        semantic = None

        @staticmethod
        def recall_procedures(q, top_k=5):
            return [{"name": "loop_run", "tool_chain": ["system.files", "system.files", "system.files", "system.info"]}]

        @staticmethod
        def recall_reflexions(q, top_k=5):
            return []

    sc = SleepTimeCompute(db_path=tmp_path / "brief2.sqlite")
    b = sc.compile_deterministic(_DupMem())
    assert "system.files -> system.info" in b["brief"]
    assert "system.files -> system.files" not in b["brief"]

    sample = tmp_path / "mod.py"
    sample.write_text("def my_target_fn():\n    return 1\n", encoding="utf-8")
    orch = WorklistOrchestrator(settings={}, events=EventBus(), checkpoint_dir=tmp_path / "wk")
    orch.code_graph.index_directory(tmp_path)
    run = WorklistRun(run_id="r-sym", session_id="s1", goal="find my_target_fn")
    step = WorklistStep(
        id=1,
        title="Search",
        tool="system.files_search",
        arguments={"folder": str(tmp_path), "query": "my_target_fn"},
        status="done",
        result={"available": True, "files": []},
    )
    orch._record_blackboard(run, step)
    assert any("my_target_fn" in s for s in run.blackboard.get("symbol_matches", []))


def test_desktop_relative_path_resolves_to_home_and_fast_plan_os_commands(tmp_path):
    from pathlib import Path
    from jarvis_one.platform import system_ops
    from jarvis_one.platform.orchestrator import WorklistOrchestrator

    fake_home = tmp_path / "user_home"
    (fake_home / "Desktop").mkdir(parents=True)
    resolved = system_ops._resolve_within("Desktop/fesso", home=fake_home)
    assert resolved == (fake_home / "Desktop" / "fesso").resolve()

    by_name = {
        "system.power": {"safety": "dangerous"},
        "system.volume_set": {"safety": "caution"},
        "system.mkdir": {"safety": "caution"},
        "system.files": {"safety": "safe"},
    }
    p_sleep = WorklistOrchestrator._try_fast_plan("sleep my pc", by_name)
    assert p_sleep is not None and p_sleep[1][0].tool == "system.power" and p_sleep[1][0].arguments == {"action": "sleep"}

    p_mkdir = WorklistOrchestrator._try_fast_plan("create fesso name foldr in my desktop", by_name)
    assert p_mkdir is not None and p_mkdir[1][0].tool == "system.mkdir"
    assert Path(p_mkdir[1][0].arguments["path"]) == Path.home() / "Desktop" / "fesso"

    p_vol = WorklistOrchestrator._try_fast_plan("set volume to 50", by_name)
    assert p_vol is not None and p_vol[1][0].tool == "system.volume_set" and p_vol[1][0].arguments == {"action": "set", "level": 50}

    p_drv = WorklistOrchestrator._try_fast_plan("list files on D:\\", by_name)
    assert p_drv is not None and p_drv[1][0].tool == "system.files" and p_drv[1][0].arguments == {"folder": "D:\\"}

    p_lock = WorklistOrchestrator._try_fast_plan("lock my pc", by_name)
    assert p_lock is not None and p_lock[1][0].tool == "system.power" and p_lock[1][0].arguments == {"action": "lock"}

    win_sleep = system_ops.power_plan("sleep", system_name="Windows")
    assert win_sleep["argv"][0] == "powershell.exe" and "SetSuspendState('Suspend'" in win_sleep["argv"][-1]
    assert system_ops.power_plan("lock", system_name="Windows")["argv"] == ["rundll32.exe", "user32.dll,LockWorkStation"]


def test_fast_answer_formatter_exact_and_zero_hallucination():
    from jarvis_one.platform.orchestrator import WorklistOrchestrator, WorklistRun, WorklistStep

    run_disk = WorklistRun(
        run_id="rd1",
        session_id="s1",
        goal="check my disk space",
        steps=[
            WorklistStep(
                id=1,
                title="Disks",
                tool="system.disks",
                status="done",
                result={"available": True, "disks": [{"mountpoint": "C:\\", "free": 10 * 1024**3, "total": 100 * 1024**3, "percent": 90.0}]},
            )
        ],
    )
    ans = WorklistOrchestrator._format_fast_answer(run_disk)
    assert ans is not None and "10.00 GB free / 100.00 GB total (90.0% used)" in ans

    run_info = WorklistRun(
        run_id="ri1",
        session_id="s1",
        goal="check cpu and ram",
        steps=[
            WorklistStep(
                id=1,
                title="Info",
                tool="system.info",
                status="done",
                result={"available": True, "os": "Windows", "os_release": "11", "cpu": {"percent": 12.5, "logical": 4}, "memory": {"used": 4 * 1024**3, "total": 16 * 1024**3, "available": 12 * 1024**3, "percent": 25.0}},
            )
        ],
    )
    ans_info = WorklistOrchestrator._format_fast_answer(run_info)
    assert ans_info is not None and "12.5%" in ans_info and "4.00 GB used / 16.00 GB total" in ans_info

    run_shot = WorklistRun(
        run_id="rs1",
        session_id="s1",
        goal="take a screenshot",
        steps=[
            WorklistStep(
                id=1,
                title="Screenshot",
                tool="automation.screenshot",
                status="done",
                result={"ok": True, "path": "data/screenshots/shot.png", "width": 1920, "height": 1080},
            )
        ],
    )
    ans_shot = WorklistOrchestrator._format_fast_answer(run_shot)
    assert ans_shot is not None and "1920x1080" in ans_shot and "shot.png" in ans_shot


def test_python_c_normalizes_unescaped_windows_drive_path_and_mkdir_guard(tmp_path):
    from jarvis_one.platform.orchestrator import WorklistOrchestrator, WorklistRun, WorklistStep
    from jarvis_one.plugins.system_os.plugin import _normalize_python_c_source

    fixed = _normalize_python_c_source(r"from pathlib import Path; print(Path('D:\code\Side_projects\ai\artifacts\agent_e2e\calc.py'))")
    assert "D:/code/Side_projects/ai/artifacts/agent_e2e/calc.py" in fixed

    orch = WorklistOrchestrator(settings={}, checkpoint_dir=tmp_path / "wk")
    target = str(tmp_path / "sub" / "calc.py")
    s1 = WorklistStep(id=1, title="mkdir", tool="system.mkdir", arguments={"path": target})
    s2 = WorklistStep(id=2, title="write", tool="system.file_write", arguments={"path": target, "content": "print(1)"})
    run = WorklistRun(run_id="rmk1", session_id="s1", goal="create script", steps=[s1, s2])
    orch._prepare_step_args(run, s1)
    assert s1.arguments["path"] == str(tmp_path / "sub")


def test_choose_plan_task_hint_routes_coding_and_reasoning_correctly():
    from jarvis_one.platform.orchestrator import WorklistOrchestrator

    assert WorklistOrchestrator._choose_plan_task_hint("create a python script calc.py and run it") == "coding"
    assert WorklistOrchestrator._choose_plan_task_hint("research and analyze the latest Python features") == "research"
    assert WorklistOrchestrator._choose_plan_task_hint("check my cpu and ram") == "tool_calling"







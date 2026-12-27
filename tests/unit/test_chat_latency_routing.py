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


def test_t1_casual_checkin_skips_tools_in_orchestrator() -> None:
    import asyncio
    from jarvis_one.platform.orchestrator import WorklistOrchestrator, is_casual_checkin

    assert is_casual_checkin("hey bro, quick check — how are you doing?") is True
    assert is_casual_checkin("check disk usage on C:") is False
    assert is_casual_checkin("hey open chrome") is False

    seen: dict = {}

    class _FakeRouter:
        default = "gguf-local"

        async def chat(self, messages, *, system=None, task_hint=None, **kwargs):
            seen["task_hint"] = task_hint
            seen["system"] = system
            return {"content": "All good, ready when you are!", "backend": "gguf-lfm", "model": "gguf-lfm"}

    orch = WorklistOrchestrator(models=_FakeRouter())
    run = asyncio.run(orch.run("hey bro, quick check — how are you doing?", session_id="t1-sid"))
    assert run.intent == "chat"
    assert run.steps == []
    assert seen["task_hint"] == "simple"
    assert run.backend_used == "gguf-lfm"


def test_t2_simple_identity_caps_context_and_routes_simple(monkeypatch) -> None:
    captured: dict = {}

    class _FakeRouter:
        default = "gguf-local"

        async def chat(self, messages, *, system=None, task_hint=None, **kwargs):
            captured["task_hint"] = task_hint
            captured["messages"] = messages
            return {"content": "You are Shantanu.", "backend": "gguf-lfm", "model": "gguf-lfm"}

    class _FakeOrch:
        __module__ = "jarvis_one.platform.orchestrator"

        def _core_context_block(self, session_id: str) -> str:
            return "Core User Facts:\n- User Name: Shantanu\n- Preferred Python: python\n" + ("x" * 900)

    fake_memory = MagicMock()
    fake_memory.recent_turns.return_value = [{"user_input": "old", "assistant_response": "old reply"}]
    fake_memory.last_recall_result = {}

    monkeypatch.setattr(routes, "get_models", lambda: _FakeRouter())
    monkeypatch.setattr(routes, "get_orchestrator", lambda: _FakeOrch())
    monkeypatch.setattr(routes, "get_memory", lambda: fake_memory)

    with TestClient(app) as client:
        resp = client.post(
            "/api/chat",
            json={"session_id": "t2-sid", "message": "who am I to you?", "mode": "auto"},
        )
        assert resp.status_code == 200
        fake_memory.recall.assert_not_called()
        assert captured["task_hint"] == "simple"
        ctx_msg = captured["messages"][0]["content"]
        assert "Shantanu" in ctx_msg
        assert len(ctx_msg) <= 660
        assert len(captured["messages"]) == 2  # context + user turn only (no verbose history)

    # Multi-source audit queries must still route to memory (4B) rather than simple.
    assert routes._is_simple_identity_fact_lookup("what do you know about me?") is False
    assert routes._is_simple_identity_fact_lookup("user memory card") is False
    assert routes._infer_chat_task_hint("what do you know about me?") == "memory"


def test_t4_hinglish_prompt_contract_and_bilingual_routing() -> None:
    from jarvis_one.platform import orchestrator as orch_mod

    expected_line = "Match the user's language and script (reply in Hinglish, Hindi, or Bengali when the user writes in them)."
    assert expected_line in routes.JARVIS_CHAT_SYSTEM_PROMPT
    assert orch_mod.JARVIS_CHAT_SYSTEM_PROMPT == routes.JARVIS_CHAT_SYSTEM_PROMPT
    assert routes._infer_chat_task_hint("bhai SQLite WAL mode kya hota hai, 2 line mein batao") == "bilingual"
    assert routes._infer_chat_task_hint("বাংলায় বলো SQLite WAL কি") == "bilingual"


def test_t6_codeact_log_aggregation_uses_exec_python(tmp_path) -> None:
    import asyncio
    from jarvis_one.platform.orchestrator import WorklistOrchestrator

    log_file = tmp_path / "sample.log"
    out_file = tmp_path / "summary.json"
    log_file.write_text(
        "2026-12-25 ERROR code=E104 boom\n2026-12-25 ERROR code=E209 bad\n2026-12-25 ERROR code=E104 again\n",
        encoding="utf-8",
    )
    goal = (
        f'Read {log_file}, count how many ERROR lines exist, list the unique error codes sorted ascending, '
        f'and save JSON {{"error_count": <int>, "codes": [<str>, ...]}} to {out_file}.'
    )
    assert WorklistOrchestrator._is_log_or_data_aggregation_goal(goal) is True

    script = (
        "```python\n"
        "import json, re, pathlib\n"
        f"lines = pathlib.Path(r'{log_file}').read_text(encoding='utf-8').splitlines()\n"
        "errs = [l for l in lines if 'ERROR' in l]\n"
        "codes = sorted({m.group(1) for l in errs if (m := re.search(r'code=([A-Za-z0-9_-]+)', l))})\n"
        "out = {'error_count': len(errs), 'codes': codes}\n"
        f"pathlib.Path(r'{out_file}').write_text(json.dumps(out, indent=2), encoding='utf-8')\n"
        "print(json.dumps(out)); print('OK')\n"
        "```"
    )

    class _FakeCoder:
        default = "gguf-coder"

        async def generate(self, *args, **kwargs):
            return {"content": script, "backend": "gguf-coder", "model": "gguf-coder"}

    orch = WorklistOrchestrator(models=_FakeCoder())
    by_name = {"exec_python": {"name": "exec_python", "safety": "caution"}}
    plan = asyncio.run(orch._try_direct_log_aggregation_plan(goal, by_name))
    assert plan is not None
    summary, steps, backend, _ = plan
    assert backend == "gguf-coder"
    assert len(steps) == 1
    assert steps[0].tool == "exec_python"
    assert "error_count" in steps[0].arguments["code"]
    assert "sample.log" in summary

    # Verify _missing_requested_output_files accepts exec_python once summary.json exists on disk.
    from jarvis_one.platform.orchestrator import WorklistRun

    out_file.write_text('{"error_count": 3, "codes": ["E104", "E209"]}\n', encoding="utf-8")
    step = steps[0]
    step.status = "done"
    step.result = {"ok": True, "stdout": "OK"}
    run = WorklistRun(
        run_id="r-t6-1",
        session_id="s1",
        goal=goal,
        goal_summary=summary,
        intent="action",
        steps=[step],
        status="completed",
        backend_used="gguf-coder",
        model_used="gguf-coder",
    )
    assert WorklistOrchestrator._missing_requested_output_files(run) == []


def test_t8_research_fast_path_single_step_and_skips_followup() -> None:
    import asyncio
    from jarvis_one.platform.orchestrator import WorklistOrchestrator, WorklistRun, WorklistStep

    goal = "Search the web for the latest stable Python 3.13 release version and reply in 1-2 concise sentences including the source URL."
    by_name = {"research.deep_run": {"name": "research.deep_run", "safety": "caution"}}
    fast = WorklistOrchestrator._try_fast_research_plan(goal, by_name)
    assert fast is not None
    summary, steps = fast
    assert len(steps) == 1
    assert steps[0].tool == "research.deep_run"
    assert steps[0].arguments["depth"] == 1
    assert "Python 3.13" in steps[0].arguments["topic"]

    # Format fast answer returns report + any missing URL directly without LLM synthesis.
    step = steps[0]
    step.status = "done"
    step.result = {
        "available": True,
        "report": "Python 3.13.5 is the latest maintenance release.",
        "sources": [{"url": "https://www.python.org/downloads/"}],
    }
    run = WorklistRun(
        run_id="r-fast-1",
        session_id="s1",
        goal=goal,
        goal_summary=summary,
        intent="action",
        steps=[step],
        status="completed",
        backend_used="deterministic",
        model_used="research-fast-path",
    )
    ans = WorklistOrchestrator._format_fast_answer(run)
    assert ans is not None
    assert "Python 3.13.5" in ans
    assert "https://www.python.org/downloads/" in ans

    orch = WorklistOrchestrator(models=object())
    followups = asyncio.run(orch._maybe_plan_followup(run, backend=None))
    assert followups == []


def test_fast_plan_freedom_single_step_and_pwsh_and_smart_delete(tmp_path) -> None:
    from jarvis_one.platform.orchestrator import WorklistOrchestrator
    from jarvis_one.platform.temp_cleanup_policy import extract_delete_targets, is_smart_delete_auto_approved_path
    from jarvis_one.plugins.system_os.plugin import _preferred_powershell_exe
    import os
    from pathlib import Path

    by_name = {
        "system.info": {"name": "system.info", "safety": "safe"},
        "system.open": {"name": "system.open", "safety": "caution"},
        "system.shell": {"name": "system.shell", "safety": "dangerous"},
        "system.file_write": {"name": "system.file_write", "safety": "caution"},
        "automation.ui_tree": {"name": "automation.ui_tree", "safety": "safe"},
    }
    # F1 Oxford comma
    p1 = WorklistOrchestrator._try_fast_plan("check my OS info, CPU, RAM, and disks", by_name)
    assert p1 is not None and p1[1][0].tool == "system.info"
    # F6 single app launch
    p6 = WorklistOrchestrator._try_fast_plan("open notepad", by_name)
    assert p6 is not None and p6[1][0].tool == "system.open" and p6[1][0].arguments["target"] == "notepad"
    # F7 UIA tree
    p7 = WorklistOrchestrator._try_fast_plan("inspect the active foreground window UI controls using automation.ui_tree", by_name)
    assert p7 is not None and p7[1][0].tool == "automation.ui_tree"
    # F3 shell version command
    p3 = WorklistOrchestrator._try_fast_plan("Use system.shell to run $PSVersionTable.PSVersion.ToString() and reply with the version.", by_name)
    assert p3 is not None and p3[1][0].tool == "system.shell"
    # Smart-delete wrapper unwrapping (powershell -Command / cmd /c)
    tmp_file = tmp_path / "jarvis_scratch.tmp"
    tmp_file.write_text("x", encoding="utf-8")
    wrapped_ps = {"tool": "system.shell", "arguments": {"argv": ["powershell", "-NoProfile", "-Command", f"Remove-Item -LiteralPath '{tmp_file}' -Force"]}}
    assert extract_delete_targets(wrapped_ps) == [str(tmp_file)]
    assert is_smart_delete_auto_approved_path(tmp_file) is True
    wrapped_cmd = {"tool": "system.shell", "arguments": {"argv": ["cmd", "/c", "del", "/f", "/q", str(tmp_file)]}}
    assert extract_delete_targets(wrapped_cmd) == [str(tmp_file)]
    # Portable pwsh 7 preferred when present on Windows
    if os.name == "nt":
        assert Path(_preferred_powershell_exe()).stem.lower() == "pwsh"


def test_cancel_and_deadline_aborts_inflight_backend_call() -> None:
    import asyncio
    from fastapi import HTTPException

    state = {"cancelled": False, "finished": False}

    class _FakeDisconnectedRequest:
        def __init__(self) -> None:
            self.checks = 0

        async def is_disconnected(self) -> bool:
            self.checks += 1
            return self.checks >= 2

    async def _slow_backend():
        try:
            await asyncio.sleep(30.0)
            state["finished"] = True
        except asyncio.CancelledError:
            state["cancelled"] = True
            raise

    async def _run_disconnect():
        try:
            await routes._run_with_cancel_and_deadline(
                _slow_backend(),
                _FakeDisconnectedRequest(),
                timeout_s=10.0,
                label="test-disconnect",
            )
        except HTTPException as exc:
            return exc.status_code
        return 200

    assert asyncio.run(_run_disconnect()) == 499
    assert state["cancelled"] is True
    assert state["finished"] is False

    state2 = {"cancelled": False}

    async def _slow_backend2():
        try:
            await asyncio.sleep(30.0)
        except asyncio.CancelledError:
            state2["cancelled"] = True
            raise

    async def _run_timeout():
        try:
            await routes._run_with_cancel_and_deadline(
                _slow_backend2(),
                None,
                timeout_s=0.1,
                label="test-timeout",
            )
        except HTTPException as exc:
            return exc.status_code
        return 200

    assert asyncio.run(_run_timeout()) == 504
    assert state2["cancelled"] is True


def test_e02_multidrive_telemetry_fast_path_and_instant_grammar_guard() -> None:
    from jarvis_one.desktop.instant_grammar import InstantDesktopGrammar
    from jarvis_one.platform.orchestrator import WorklistOrchestrator, WorklistRun, WorklistStep
    from jarvis_one.platform.system_ops import get_system_info

    by_name = {"system.info": {"name": "system.info", "safety": "safe"}}
    p = WorklistOrchestrator._try_fast_plan("check CPU, RAM, and free disk space on C: and D:", by_name)
    assert p is not None and p[1][0].tool == "system.info"
    info = get_system_info()
    assert isinstance(info.get("disks"), list) and len(info["disks"]) >= 1

    st = WorklistStep(id=1, title="info", tool="system.info", status="done", result=info)
    run = WorklistRun(run_id="r-e02", session_id="s", goal="check CPU, RAM, and free disk space on C: and D:", goal_summary="info", intent="action", steps=[st], status="completed")
    ans = WorklistOrchestrator._format_fast_answer(run)
    assert ans is not None and "Disk (" in ans

    gm = InstantDesktopGrammar()
    m1 = gm.match("Open Notepad and type JARVIS_E2E_OK_2026")
    assert m1.matched is False
    m2 = gm.match("Open Calculator and compute 42 * 19")
    assert m2.matched is False
    m3 = gm.match("Open Notepad")
    assert m3.matched is True and m3.action["op"] == "launch"


def test_real_jobs_intent_fast_paths_and_verifiers(tmp_path):
    """Covers J01/J03/J04/J05/J06/J07/J10b fixes from real natural-language job gauntlet."""
    import jarvis_one.platform.orchestrator as orch_mod
    from jarvis_one.platform.orchestrator import WorklistOrchestrator, WorklistRun, WorklistStep

    assert orch_mod.is_casual_checkin("yo jarvis, u there?") is True
    assert orch_mod.is_casual_checkin("nice, thanks! all good here too") is True

    m = orch_mod._software_request("hey is brave installed on my pc?")
    assert m is not None and m.group("remove") is None and m.group("name").lower() == "brave"

    cat = {
        k: {"safety": "safe"}
        for k in ("system.info", "system.processes", "system.mkdir", "system.shell", "exec_python")
    }
    mk = WorklistOrchestrator._try_fast_plan(
        "create a folder named jarvis_job_probe_20261227 on my desktop using cmd", cat
    )
    assert mk is not None and mk[1][0].tool == "system.mkdir"
    assert "jarvis_job_probe_20261227" in mk[1][0].arguments["path"]

    j06 = WorklistOrchestrator._try_fast_plan(
        "my pc feels a bit slow right now, check CPU, RAM, and top 3 memory-hungry processes", cat
    )
    assert j06 is not None and [s.tool for s in j06[1]] == ["system.info", "system.processes"]
    assert j06[1][1].arguments == {"sort_by": "memory", "limit": 3}
    r06 = WorklistRun(
        run_id="j06",
        session_id="s",
        goal="check",
        goal_summary="check",
        steps=[
            WorklistStep(
                id=1, title="info", tool="system.info", status="done",
                result={"cpu": {"percent": 12.5}, "memory": {"percent": 55.0, "used": 8 * 1024**3, "total": 16 * 1024**3}},
            ),
            WorklistStep(
                id=2, title="procs", tool="system.processes", status="done",
                result={"processes": [{"name": "python.exe", "pid": 1, "memory_percent": 5.0, "cpu_percent": 1.0}]},
            ),
        ],
    )
    ans06 = WorklistOrchestrator._format_fast_answer(r06)
    assert ans06 is not None and "CPU: 12.5%" in ans06 and "RAM: 55.0%" in ans06 and "python.exe" in ans06

    j07 = WorklistOrchestrator._try_fast_plan(
        r"download https://github.com/jqlang/jq/releases/latest/download/jq-windows-amd64.exe into C:\Temp\jq\jq.exe and run it with --version",
        cat,
    )
    assert j07 is not None and [s.tool for s in j07[1]] == ["exec_python", "system.shell"]

    sub = tmp_path / "desk"
    sub.mkdir()
    todo = sub / "todo.txt"
    todo.write_text("buy milk\npush code\ncheck ram\n", encoding="utf-8")
    r05 = WorklistRun(
        run_id="j05",
        session_id="s",
        goal=f"inside {sub}, make a file todo.txt with 3 lines: buy milk, push code, check ram",
        goal_summary="todo",
        steps=[
            WorklistStep(
                id=1, title="write", tool="exec_python", status="done",
                arguments={"code": f"open(r'{todo}', 'w').write('ok')"},
                result={"ok": True, "stdout": "done"},
            )
        ],
    )
    assert WorklistOrchestrator._missing_requested_output_files(r05) == []

    orch = WorklistOrchestrator.__new__(WorklistOrchestrator)
    script_p = tmp_path / "big.py"
    script_p.write_text("print('hi')\n", encoding="utf-8")
    r10 = WorklistRun(
        run_id="j10b",
        session_id="s",
        goal=f"write a python script at {script_p} that prints the 3 largest files, and run it",
        goal_summary="big",
        intent="action",
        steps=[
            WorklistStep(
                id=1, title="Write big.py", tool="system.file_write", status="done",
                arguments={"path": str(script_p), "content": "print('hi')\n"},
                result={"ok": True},
            ),
            WorklistStep(
                id=2, title="Run big.py", tool="system.shell", status="done",
                arguments={"command": f"python {script_p}"},
                result={"ok": True, "stdout": "big1.bin - 9000 bytes"},
            ),
        ],
    )
    assert orch._missing_coding_verification(r10) is False
    assert "big1.bin" in (WorklistOrchestrator._format_fast_answer(r10) or "")
    assert orch._choose_plan_task_hint("make todo.txt with buy milk, push code, check ram") != "coding"


def test_tool_shell_prefers_command_over_truncated_argv(tmp_path):
    """When an LLM supplies both `command` and a broken/truncated `argv`, `_tool_shell` runs `command`."""
    import asyncio
    import sys
    from jarvis_one.plugins.system_os import plugin as sys_plugin

    script = tmp_path / "hello_arg.py"
    script.write_text("print('ARGV_FIX_OK')\n", encoding="utf-8")
    p = sys_plugin.SystemOSPlugin()
    p.enabled = True
    p.require_approval = False
    p.require_delete_approval = False
    res1 = asyncio.run(
        p._tool_shell(
            argv=[str(script)],
            command=f"{sys.executable} {script}" if " " not in sys.executable else f'"{sys.executable}" "{script}"',
            approved=True,
        )
    )
    assert res1.get("ok") is True and "ARGV_FIX_OK" in str(res1.get("stdout") or "")
    pipe_cmd = "Write-Output 'PIPE_OK'" if sys.platform == "win32" else "echo PIPE_OK"
    res2 = asyncio.run(
        p._tool_shell(
            argv=["nonexistent_tool_placeholder"],
            command=pipe_cmd + (" | ForEach-Object { $_ }" if sys.platform == "win32" else " | cat"),
            approved=True,
        )
    )
    assert res2.get("ok") is True and "PIPE_OK" in str(res2.get("stdout") or "")




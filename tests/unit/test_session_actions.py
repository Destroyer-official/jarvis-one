import asyncio
import os
import subprocess
import sys
import uuid

import pytest

from jarvis_one.platform import system_ops
from jarvis_one.platform.events import EventBus
from jarvis_one.platform.orchestrator import WorklistOrchestrator, WorklistRun, WorklistStep
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.registry import PluginRegistry
from jarvis_one.plugins.system_os.plugin import SystemOSPlugin


def agent(tmp_path, models):
    context = PluginContext(settings={"system_os": {"enabled": True, "require_approval": True,
                            "audit_log": str(tmp_path / "audit.jsonl")}}, events=EventBus())
    registry = PluginRegistry(context)
    registry.register(SystemOSPlugin())
    return WorklistOrchestrator(settings={}, registry=registry, models=models, checkpoint_dir=tmp_path)


def test_greeting_with_history_keeps_fast_backend(tmp_path):
    class Model:
        async def chat(self, messages, **options):
            assert options["task_hint"] == "simple"
            assert options["max_tokens"] <= 80
            assert messages[0]["content"] == "Earlier greeting"
            return {"content": "hello"}

    orch = agent(tmp_path, Model())
    for goal in ("hello bro", "how are you"):
        run = asyncio.run(orch.run(goal, history=[{"role": "assistant", "content": "Earlier greeting"}]))
        assert run.final_answer == "hello"


def test_followup_only_uses_recent_failed_inspection_in_same_session(tmp_path):
    orch = agent(tmp_path, object())
    goal = "can you close running chrome browser"
    plan = orch._try_fast_plan(goal, {"system.close_app": {"safety": "dangerous"}})
    assert plan[1][0].arguments == {"app": "chrome"}
    prior = WorklistRun("old", "same", goal, status="failed",
                        steps=[WorklistStep(1, "Inspect", "system.apps_running", status="done")])
    orch._save_run(prior)
    for sid in ("different", "same"):
        run = asyncio.run(orch.run("i want you stop  it  do end task", session_id=sid,
                          delete_only_approval=False, history=[{"role": "user", "content": goal}]))
        if sid == "same":
            assert run.status == "awaiting_approval"
            assert run.steps[0].arguments == {"app": "chrome"}
        else:
            assert not run.steps and "Which application" in run.final_answer


@pytest.mark.skipif(os.name != "nt", reason="Windows window manager")
def test_verified_close_owned_window(tmp_path, monkeypatch):
    import win32gui
    import win32process
    import psutil
    title = "test-" + uuid.uuid4().hex
    script = ("import tkinter as tk,sys; root=tk.Tk(); root.withdraw(); root.title(sys.argv[1]); "
              "root.after(15000, root.destroy); root.mainloop()")
    with subprocess.Popen([sys.executable, "-c", script, title]) as proc:
        async def exercise():
            for _ in range(100):
                hwnd = win32gui.FindWindow(None, title)
                if hwnd:
                    break
                await asyncio.sleep(0.05)
            assert hwnd
            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            assert pid in {proc.pid, *(child.pid for child in psutil.Process(proc.pid).children(recursive=True))}
            windows = [{"pid": pid, "hwnd": hwnd}]
            monkeypatch.setattr(system_ops, "running_windows", lambda limit: {"available": True, "windows": windows})
            name = psutil.Process(pid).name()
            windows.append(windows[0])
            assert not system_ops.close_app_window(name)["ok"]
            windows.pop()
            orch = agent(tmp_path, object())
            run = await orch.run("close " + name, approved_dangerous=True)
            assert run.status == "completed", run.errors
            assert not win32gui.IsWindow(hwnd)
            assert run.steps[0].result["closed"]
        asyncio.run(exercise())


def test_software_inventory_never_proves_removal(tmp_path, monkeypatch):
    from jarvis_one.plugins.system_os import plugin
    monkeypatch.setattr(plugin, "installed_apps", lambda limit: {
        "available": True, "apps": [{"name": "Brave", "version": "1.2", "uninstall": "private"}]})
    orch = agent(tmp_path, object())
    for msg in ("is brave in installed my sys", "uninstall brave", "is Missing installed?"):
        run = asyncio.run(orch.run(msg))
        assert [s.tool for s in run.steps] == ["system.apps_installed"]
        assert "private" not in str(run.steps[0].result)
        assert run.trace[0]["ts"] == run.sent_at
        assert any(e["stage"] == "routing" for e in run.trace)
        if msg.startswith("uninstall"):
            assert run.status == "failed" and "No uninstall was performed" in run.final_answer
        elif "Missing" in msg:
            assert "No exact match" in run.final_answer
        else:
            assert "Brave 1.2" in run.final_answer


def test_typo_greeting_does_not_promise_unrequested_action(tmp_path):
    class Model:
        async def chat(self, messages, **kwargs):
            assert kwargs["task_hint"] == "simple"
            assert messages[-1]["content"].endswith("hello")
            return {"content": "I'll proceed with the next step."}
    run = asyncio.run(agent(tmp_path, Model()).run("helo"))
    assert not run.steps and "next step" not in run.final_answer


def test_public_progress_precedes_model_result(tmp_path):
    events = []

    class Model:
        async def generate(self, *args, **kwargs):
            assert [ev["stage"] for ev in events] == ["routing", "context", "planner"]
            assert events[-1]["candidates"]
            return {"parsed": {"intent": "chat", "goal_summary": "Explanation",
                               "reply": "A short explanation.", "steps": []}}

    orch = agent(tmp_path, Model())
    orch.events = EventBus()
    orch.events.subscribe("agent.progress", lambda ev: events.append(ev.payload))
    run = asyncio.run(orch.run("Compare the available desktop applications"))
    assert events[-1]["stage"] == "synthesizing"
    assert all(ev["run_id"] == run.run_id for ev in events)
    assert all("thinking" not in ev for ev in events)


def test_explanatory_and_translation_prompts_use_llm_and_never_echo_goal(tmp_path):
    class Model:
        def __init__(self):
            self.chat_calls = 0

        async def generate(self, *args, **kwargs):
            return {
                "backend": "llama_swap",
                "model": "qwen3.5-4b",
                "parsed": {"intent": "chat", "goal_summary": args[0], "reply": "", "steps": []},
            }

        async def chat(self, messages, **kwargs):
            self.chat_calls += 1
            return {
                "backend": "llama_swap",
                "model": "qwen3.5-4b",
                "content": f"LLM answer #{self.chat_calls}",
            }

    model = Model()
    orch = agent(tmp_path, model)
    prompts = (
        "Compare synchronous vs async FastAPI endpoints in plain English with one tiny analogy.",
        "Translate this technical message into polite, clear client English: 'ur api returns 500 cuz u forgot auth header lol'.",
    )
    for prompt in prompts:
        run = asyncio.run(orch.run(prompt))
        assert run.backend_used == "llama_swap"
        assert run.model_used == "qwen3.5-4b"
        assert run.final_answer.startswith("LLM answer #")
        assert run.final_answer != prompt

    no_model_orch = agent(tmp_path, object())
    for prompt in prompts:
        run = asyncio.run(no_model_orch.run(prompt))
        assert run.final_answer != prompt
        assert "No local model backend is available" in run.final_answer


def test_working_brief_recent_24h_includes_timestamped_updates_and_gateway_fallback(tmp_path, monkeypatch):
    from jarvis_one.gateway import routes
    from jarvis_one.platform.sleep_compute import SleepTimeCompute

    sc = SleepTimeCompute(db_path=tmp_path / "working_brief.sqlite")
    sc.save_brief("<working_brief>\n- update alpha\n</working_brief>", source_mode="deterministic")
    sc.save_brief("<working_brief>\n- update beta\n</working_brief>", source_mode="sleep_ace_delta")

    orch = agent(tmp_path, object())
    orch.sleep_compute = sc
    recalled = orch._recall_context("hud:owner", "Summarize my top 5 recent working-brief updates from the last 24 hours.")
    assert "[memory_tier=working_brief_recent_24h]" in recalled
    assert "created_at=" in recalled
    assert "update alpha" in recalled
    assert "update beta" in recalled

    monkeypatch.setattr("jarvis_one.platform.sleep_compute.SleepTimeCompute", lambda *a, **kw: sc)
    ctx = routes._build_chat_memory_context(
        [],
        message="Summarize my top 5 recent working-brief updates from the last 24 hours.",
        session_id="hud:owner",
        orchestrator=None,
    )
    assert "[memory_tier=working_brief_recent_24h]" in ctx
    assert "update alpha" in ctx
    assert "update beta" in ctx

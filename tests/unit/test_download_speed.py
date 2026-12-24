"""Regression coverage for measurement, verified follow-ups and launch-only plans."""
import asyncio

import pytest

from jarvis_one.platform.events import EventBus
from jarvis_one.platform.orchestrator import WorklistOrchestrator, WorklistRun, WorklistStep
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.registry import PluginRegistry
from jarvis_one.plugins.system_os import bandwidth
from jarvis_one.plugins.system_os.plugin import SystemOSPlugin
from jarvis_one.plugins.whatsapp_bridge.plugin import WhatsAppBridgePlugin


def test_whatsapp_download_conversation(tmp_path, monkeypatch):
    calls = []

    async def direct():
        calls.append("direct")
        return 12.5

    async def browser():
        calls.append("browser")
        return 22

    def shell():
        calls.append("shell")
        return 18.5

    monkeypatch.setattr(bandwidth, "_download", direct)
    monkeypatch.setattr(bandwidth, "_fast", browser)
    monkeypatch.setattr(bandwidth, "_powershell", shell)
    reg = PluginRegistry(PluginContext(settings={}, events=EventBus()))
    reg.register(SystemOSPlugin())
    bridge = WhatsAppBridgePlugin()
    bridge._local_orchestrator = WorklistOrchestrator(
        settings={}, registry=reg, models=object(), checkpoint_dir=tmp_path
    )

    async def replay():
        for i, (prompt, expected) in enumerate([
            ("Internet speed", "12.50"),
            ("Use fast.com to test internet speed", "22.00"),
            ("So what the speed", "22.00"),
            ("Now tell", "22.00"),
            ("So  do use command prompt or powershell to test internet speed", "18.50"),
            ("What", "18.50"),
            ("use command prompt or powershell to test internet speed", "18.50"),
        ]):
            result = await bridge._run_worklist_goal(
                prompt, sender_norm="10001", chat_id="10001", message_id=str(i),
                is_group=False, fallback_chat_on_chat_intent=True,
            )
            assert result["outcome"] == "ok", result
            assert expected + " Mbps" in result["reply"]
        assert bridge._session_messages(bridge._session_id("10002", "10002"), "What") == [
            {"role": "user", "content": "What"}
        ]

    asyncio.run(replay())
    assert calls == ["direct", "browser", "shell", "shell"]


def test_retry_and_invalid_result(monkeypatch):
    values = iter([float("nan"), 14, 0, -1])

    async def probe():
        return next(values)

    monkeypatch.setattr(bandwidth, "_download", probe)
    result = asyncio.run(bandwidth.measure_download())
    assert result["attempts"] == 2 and result["download_mbps"] == 14
    assert not asyncio.run(bandwidth.measure_download())["ok"]
    assert not asyncio.run(bandwidth.measure_download("untrusted"))["ok"]
    with pytest.raises(ValueError):
        bandwidth._rate(5, 0.1)


def test_no_fabricated_success(tmp_path):
    orch = WorklistOrchestrator(settings={}, checkpoint_dir=tmp_path)
    step = WorklistStep(1, "Measure", "system.download_speed")
    assert orch._verify_step_outcome(step, {"ok": True, "latency": 15})
    run = WorklistRun("a", "b", "Open example.com and summarize the page",
                      steps=[WorklistStep(1, "Launch", "system.open", status="done")])
    assert orch._needs_observation(run)
    run.goal = (
        r"Open C:\Temp\invoice.py and test_invoice.py. Run pytest, diagnose the bugs, "
        "fix invoice.py, and rerun pytest until every test passes."
    )
    assert orch._needs_observation(run)
    test_step = WorklistStep(
        2,
        "Run pytest",
        "exec_python",
        status="done",
        arguments={"code": "import pytest; pytest.main(['test_invoice.py'])"},
        result={"ok": True, "stdout": "2 failed, 2 passed in 1.25s"},
    )
    run.steps.append(test_step)
    assert orch._needs_observation(run)
    test_step.result = {"ok": True, "stdout": "4 passed in 1.25s"}
    assert not orch._needs_observation(run)
    run.steps.append(
        WorklistStep(
            3,
            "Rerun pytest",
            "exec_python",
            status="done",
            arguments={"code": "import pytest; pytest.main(['test_invoice.py'])"},
            result={"ok": True, "stdout": "1 failed, 3 passed in 1.25s"},
        )
    )
    assert orch._needs_observation(run)
    run.goal = "Open https://example.com/test"
    assert not orch._needs_observation(run)
    for prompt in ("Don't test my internet speed", "Internet speed and delete files",
                   "How do I test internet speed?", "Upload speed"):
        assert orch._try_fast_plan(prompt, {"system.download_speed": {}}) is None


def test_result_recall_requires_matching_session_and_history(tmp_path):
    orch = WorklistOrchestrator(settings={}, checkpoint_dir=tmp_path)
    prior = WorklistRun("previous", "one", "Check disk space", status="completed",
                        steps=[WorklistStep(1, "Disk", "system.disks", status="done")],
                        final_answer="12 GB free")
    orch._save_run(prior)
    followup = WorklistRun("followup", "one", "Repeat the last result",
                           history=[{"role": "assistant", "content": "12 GB free"}])
    assert orch._previous_result(followup) == "12 GB free"
    followup.session_id = "two"
    assert orch._previous_result(followup) is None
    followup.session_id = "one"
    followup.goal = "So what the speed"
    assert orch._previous_result(followup) is None
    followup.goal = "Now tell"
    followup.history = [{"role": "assistant", "content": "Something else"}]
    assert orch._previous_result(followup) is None


def test_dynamic_observation_replan_avoids_launch_loop(tmp_path):
    class Planner:
        async def generate(self, prompt, **kwargs):
            assert "observation is missing" in prompt
            return {"parsed": {"done": False, "next_steps": [
                {"tool": "system.open", "arguments": {"target": "report.txt"}},
                {"tool": "system.file_read", "arguments": {"path": "report.txt"}},
            ]}}

    reg = PluginRegistry(PluginContext(settings={}, events=EventBus()))
    reg.register(SystemOSPlugin())
    orch = WorklistOrchestrator(settings={}, registry=reg, models=Planner(), checkpoint_dir=tmp_path)
    run = WorklistRun("read", "local", "Open report.txt and summarize the document",
                      steps=[WorklistStep(1, "Launch", "system.open", status="done")])
    steps = asyncio.run(orch._maybe_plan_followup(run, backend=None))
    assert [s.tool for s in steps] == ["system.file_read"]


def test_explicit_provider_failure_does_not_invent_result(tmp_path, monkeypatch):
    async def offline():
        raise TimeoutError("site unavailable")

    monkeypatch.setattr(bandwidth, "_fast", offline)
    reg = PluginRegistry(PluginContext(settings={}, events=EventBus()))
    reg.register(SystemOSPlugin())
    orch = WorklistOrchestrator(settings={}, registry=reg, models=object(), checkpoint_dir=tmp_path)
    run = asyncio.run(orch.run("Test my internet speed on fast.com", session_id="offline"))
    assert run.status == "failed"
    assert len(run.steps) == 1 and run.steps[0].status == "failed"
    assert "No download speed verified" in run.final_answer
    assert "Mbps" not in run.final_answer


def test_process_inventory_cannot_prove_termination(tmp_path):
    orch = WorklistOrchestrator(settings={}, checkpoint_dir=tmp_path)
    run = WorklistRun("check", "test", "Can you close running Chrome browser",
                      steps=[WorklistStep(1, "Check", "system.apps_running", status="done")])
    assert orch._inspection_only_close(run)
    run.goal = "List running applications"
    assert not orch._inspection_only_close(run)

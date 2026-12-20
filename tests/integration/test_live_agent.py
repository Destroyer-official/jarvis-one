"""Explicitly opt into loopback inference and read-only host inspection."""
import asyncio
import os

import pytest

from jarvis_one.platform.events import EventBus
from jarvis_one.platform.model_router import ModelRouter
from jarvis_one.platform.orchestrator import WorklistOrchestrator
from jarvis_one.platform.plugin import FunctionPlugin, PluginContext
from jarvis_one.platform.registry import PluginRegistry
from jarvis_one.plugins.system_os.plugin import SystemOSPlugin

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    os.getenv("JARVIS_LIVE_AGENT") != "1", reason="requires local llama-swap",
)]


def test_live_multi_step_host_inventory(tmp_path):
    async def exercise():
        settings = {
            "system_os": {"enabled": True, "audit_log": str(tmp_path / "audit.jsonl")},
            "model_backends": {"default": "gguf-fast", "legacy": [
                {"name": "gguf-fast", "kind": "openai_compat", "base_url": "http://127.0.0.1:8080/v1"},
            ]},
        }
        context = PluginContext(settings=settings, events=EventBus())
        system = SystemOSPlugin()
        await system.setup(context)
        registry = PluginRegistry(context)
        allowed = {"system.time", "system.disks"}
        registry.register(FunctionPlugin("inventory", tools=[t for t in system.tools() if t.name in allowed]))
        await registry.setup_all()
        kwargs = dict(settings=settings, registry=registry, checkpoint_dir=tmp_path / "runs",
                      mcp_config_path=tmp_path / "no-mcp.yaml")
        agent = WorklistOrchestrator(models=ModelRouter(settings), **kwargs)
        run = await asyncio.wait_for(agent.run(
            "Perform two checks in order. First retrieve local timezone information, then list disk capacities. Use both tools.",
            backend="gguf-fast", max_steps=2, persist_memory=False, forbid_dangerous=True,
            forbidden_prefixes=("agent.", "memory.", "mcp:"),
        ), timeout=180)
        print(run.status, run.backend_used, [(s.tool, s.status, s.error) for s in run.steps], run.degraded_reason)
        assert run.status == "completed"
        assert [s.tool for s in run.steps] == ["system.time", "system.disks"]
        assert all(s.status == "done" and s.result for s in run.steps)
        restored = WorklistOrchestrator(**kwargs).get_run(run.run_id)
        assert restored and restored.status == "completed"
        assert restored.final_answer == run.final_answer and run.final_answer

    asyncio.run(exercise())


@pytest.mark.integration
@pytest.mark.skipif(os.getenv("JARVIS_LIVE_VOICE") != "1", reason="requires local Kokoro and Sherpa")
def test_live_kokoro_to_sherpa():
    import base64
    import io
    import wave

    import numpy as np
    from jarvis_one.plugins.tts_kokoro.plugin import KokoroTTSPlugin
    from jarvis_one.plugins.stt_sherpa.plugin import SherpaSTTPlugin

    async def exercise():
        context = PluginContext(settings={"voice": {}}, events=EventBus())
        speaker = KokoroTTSPlugin()
        await speaker.setup(context)
        phrase = "the quick brown fox jumps over the lazy dog"
        result = await speaker.synthesize(phrase)
        assert len(result.audio) > result.sample_rate
        data = io.BytesIO()
        with wave.open(data, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(result.sample_rate)
            wav.writeframes((np.clip(result.audio, -1, 1) * 32767).astype("<i2").tobytes())
        heard = await SherpaSTTPlugin()._tool_transcribe(
            base64.b64encode(data.getvalue()).decode(), format="wav",
        )
        assert heard["available"], heard
        assert len(set(phrase.split()) & set(heard["text"].lower().strip(".").split())) >= 6, heard["text"]

    asyncio.run(exercise())


def test_live_forge_validation_and_rollback(tmp_path):
    from jarvis_one.plugins.plugin_forge.plugin import PluginForgePlugin

    async def exercise():
        config = tmp_path / "plugins.yaml"
        config.write_text("plugins:\n", encoding="utf-8")
        settings = {
            "plugin_forge": {
                "enabled": True, "require_approval": True,
                "plugins_dir": str(tmp_path / "plugins"), "tests_dir": str(tmp_path / "tests"),
                "plugins_config": str(config), "audit_log": str(tmp_path / "audit.jsonl"),
                "llm_attempts": 2, "llm_max_tokens": 850,
            },
            "model_backends": {"default": "gguf-coder", "legacy": [
                {"name": "gguf-coder", "kind": "openai_compat", "base_url": "http://127.0.0.1:8080/v1",
                 "timeout": 150},
            ]},
        }
        forge = PluginForgePlugin()
        await forge.setup(PluginContext(settings=settings, events=EventBus(), models=ModelRouter(settings)))
        name = "word_meter"
        created = await forge._tool_create(
            name=name, description="Provide ping and word_meter.count returning a word count using only str.split().",
            mode="llm", approved=True,
        )
        assert created.get("ok"), created
        source = tmp_path / "plugins" / name / "plugin.py"
        before = source.read_bytes()
        assert b"word_meter.count" in before
        invalid = await forge._tool_upgrade(
            name=name, mode="custom", code="class Incomplete: pass", approved=True,
        )
        assert not invalid.get("ok") and source.read_bytes() == before

    asyncio.run(exercise())


@pytest.mark.skipif(os.name != "nt", reason="Windows desktop")
def test_launch_and_close_owned_windows_app(tmp_path):
    import sys
    import uuid

    import psutil
    import win32gui
    import win32process

    async def exercise():
        plugin = SystemOSPlugin()
        context = PluginContext(settings={"system_os": {
            "enabled": True, "audit_log": str(tmp_path / "desktop.jsonl"),
        }}, events=EventBus())
        await plugin.setup(context)
        title = "Jarvis test " + uuid.uuid4().hex
        program = (
            "import tkinter as tk, sys; root=tk.Tk(); root.withdraw(); "
            "root.title(sys.argv[1]); root.update_idletasks(); "
            "root.after(20000,root.destroy); root.mainloop()"
        )
        launched = await plugin._tool_launch(argv=[sys.executable, "-c", program, title], approved=True)
        assert launched["ok"], launched
        proc = psutil.Process(launched["pid"])
        try:
            for _ in range(60):
                hwnd = win32gui.FindWindow(None, title)
                if hwnd:
                    break
                await asyncio.sleep(0.1)
            assert hwnd
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            assert pid in {proc.pid, *(child.pid for child in proc.children(recursive=True))}
            win32gui.PostMessage(hwnd, 0x0010, 0, 0)  # WM_CLOSE on the test window only
            assert await asyncio.to_thread(proc.wait, 5) == 0
        finally:
            if proc.is_running():
                await plugin._tool_terminate(pid=proc.pid, approved=True)

    asyncio.run(exercise())

"""Tests for the Qwen3-TTS (llama.cpp GGUF) plugin.

Structure tests use a fake-server seam (monkeypatched
``_ensure_server_started`` / ``_post_speech`` returning a real WAV built
with the stdlib ``wave`` module, plus a fake ``Popen`` factory) — no
llama-server is launched and no model is loaded. The real round-trip
test (llama-server synthesizes a known phrase, sherpa Moonshine
transcribes it back) is skip-guarded behind
``JARVIS_QWEN3_TTS_REAL=1`` so normal unit runs never spawn the server.
"""

from __future__ import annotations

import asyncio
import base64
import io
import os
import wave
from pathlib import Path

import numpy as np
import pytest

from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.registry import PluginRegistry
from jarvis_one.plugins.tts_qwen3.plugin import Qwen3TTSPlugin

KNOWN_PHRASE = "the quick brown fox jumps over the lazy dog"
REPO_ROOT = Path(__file__).resolve().parents[2]
REAL_SMOKE = os.environ.get("JARVIS_QWEN3_TTS_REAL") == "1"


def make_context() -> PluginContext:
    return PluginContext(settings={"voice": {}}, events=EventBus())


def _fake_wav(samples: np.ndarray, sample_rate: int = 24000) -> bytes:
    """A real PCM16 WAV (sine-ready) built with the stdlib only."""
    buf = io.BytesIO()
    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2").tobytes()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


def _sine(seconds: float = 0.5, sample_rate: int = 24000) -> np.ndarray:
    t = np.linspace(0.0, seconds, int(sample_rate * seconds), endpoint=False)
    return (0.5 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def _dummy_install(tmp_path: Path) -> tuple[Path, Path]:
    """Fake exe + fake model dir so status()/command building can run."""
    exe = tmp_path / "llama-server.exe"
    exe.write_bytes(b"fake")
    model_dir = tmp_path / "qwen3-tts"
    model_dir.mkdir()
    (model_dir / "Qwen3-TTS-12Hz-1.7B-Base-Q4_K_M.gguf").write_bytes(b"x" * 64)
    (model_dir / "mmproj-Qwen3-TTS-12Hz-1.7B-Base-Q8_0.gguf").write_bytes(b"y" * 64)
    return exe, model_dir


def _install_fake_server(plugin: Qwen3TTSPlugin, wav_bytes: bytes) -> dict:
    """Monkeypatch the HTTP seam; capture the payload that was posted."""
    captured: dict = {}

    async def fake_ensure() -> bool:
        return True

    async def fake_post(payload: dict) -> bytes:
        captured["payload"] = dict(payload)
        return wav_bytes

    plugin._ensure_server_started = fake_ensure  # type: ignore[method-assign]
    plugin._post_speech = fake_post  # type: ignore[method-assign]
    return captured


# ── structure / discovery ─────────────────────────────────────────────


def test_tools_are_declared_and_plugin_discovered():
    reg = PluginRegistry(make_context())
    discovered = reg.discover()
    assert "tts_qwen3" in discovered
    declared = {spec.name for spec in reg.plugins["tts_qwen3"].tools()}
    assert declared == {"tts_qwen3.status", "tts_qwen3.synthesize"}


def test_status_is_honest_when_model_missing(tmp_path):
    plugin = Qwen3TTSPlugin(
        server_exe=tmp_path / "no-such-llama-server.exe",
        model_dir=tmp_path / "no-such-model-dir",
    )
    status = asyncio.run(plugin._tool_status())
    assert status["available"] is False
    assert status["running"] is False
    assert status["server_exe"] is None
    assert status["talker_gguf"] is None
    assert status["mmproj_gguf"] is None
    assert any("llama-server" in m for m in status["missing"])
    assert any("talker" in m for m in status["missing"])
    assert plugin._proc is None  # status must never start the server


def test_status_detects_dummy_install_without_starting(tmp_path):
    exe, model_dir = _dummy_install(tmp_path)
    plugin = Qwen3TTSPlugin(server_exe=exe, model_dir=model_dir, port=18099)
    status = asyncio.run(plugin._tool_status())
    assert status["available"] is True
    assert status["reason"] is None
    assert status["running"] is False
    assert status["port"] == 18099
    assert status["base_url"] == "http://127.0.0.1:18099"
    assert status["talker_size"] == 64
    assert status["mmproj_size"] == 64
    assert plugin._proc is None


# ── synthesis via fake server seam ────────────────────────────────────


def test_synthesize_tool_returns_real_wav_b64_and_duration(tmp_path):
    exe, model_dir = _dummy_install(tmp_path)
    plugin = Qwen3TTSPlugin(server_exe=exe, model_dir=model_dir)
    wav_bytes = _fake_wav(_sine(0.5, 24000), 24000)
    captured = _install_fake_server(plugin, wav_bytes)

    result = asyncio.run(plugin._tool_synthesize("hello from the fake server"))
    assert result["success"] is True
    assert base64.b64decode(result["audio_b64"]) == wav_bytes
    assert result["format"] == "wav"
    assert result["sample_rate"] == 24000
    assert result["channels"] == 1
    assert abs(result["duration_seconds"] - 0.5) < 0.05
    payload = captured["payload"]
    assert payload["input"] == "hello from the fake server"
    assert payload["response_format"] == "wav"
    assert payload["model"] == "tts_qwen3"
    assert "voice" not in payload  # omitted unless explicitly requested


def test_synthesize_tool_forwards_voice_when_given(tmp_path):
    exe, model_dir = _dummy_install(tmp_path)
    plugin = Qwen3TTSPlugin(server_exe=exe, model_dir=model_dir)
    captured = _install_fake_server(plugin, _fake_wav(_sine(0.25)))
    result = asyncio.run(plugin._tool_synthesize("hi", voice="some-voice"))
    assert result["success"] is True
    assert captured["payload"]["voice"] == "some-voice"


def test_provider_synthesize_decodes_and_resamples_to_16k(tmp_path):
    exe, model_dir = _dummy_install(tmp_path)
    plugin = Qwen3TTSPlugin(server_exe=exe, model_dir=model_dir)
    _install_fake_server(plugin, _fake_wav(_sine(0.5, 24000), 24000))
    result = asyncio.run(plugin.synthesize("hello"))
    assert result.sample_rate == 16000
    assert abs(len(result.audio) - 8000) <= 2  # 0.5 s resampled to 16 kHz
    assert abs(result.duration_seconds - 0.5) < 0.05
    assert float(np.max(np.abs(result.audio))) > 0.1  # real signal, not silence


def test_synthesize_never_fakes_audio_on_failure(tmp_path):
    exe, model_dir = _dummy_install(tmp_path)
    plugin = Qwen3TTSPlugin(server_exe=exe, model_dir=model_dir)

    # Server unavailable -> honest failure, empty audio.
    async def fake_ensure_fail() -> bool:
        return False

    plugin._ensure_server_started = fake_ensure_fail  # type: ignore[method-assign]
    plugin._start_error = "llama-server exited early with code 3 (fake)"
    result = asyncio.run(plugin._tool_synthesize("hello"))
    assert result["success"] is False
    assert result["audio_b64"] == ""
    assert result["duration_seconds"] == 0.0
    assert "exited early" in result["reason"]

    # Server replies with non-WAV garbage -> honest failure, empty audio.
    captured = _install_fake_server(plugin, b"this is not audio at all")
    result = asyncio.run(plugin._tool_synthesize("hello"))
    assert result["success"] is False
    assert result["audio_b64"] == ""
    assert "not a WAV" in result["reason"]
    assert captured["payload"]["input"] == "hello"


def test_synthesize_rejects_empty_text(tmp_path):
    exe, model_dir = _dummy_install(tmp_path)
    plugin = Qwen3TTSPlugin(server_exe=exe, model_dir=model_dir)
    _install_fake_server(plugin, _fake_wav(_sine()))
    result = asyncio.run(plugin._tool_synthesize("  "))
    assert result["success"] is False
    assert result["audio_b64"] == ""
    assert "empty" in result["reason"]


# ── subprocess lifecycle via fake Popen ───────────────────────────────


def test_start_server_builds_command_and_stops_cleanly(tmp_path):
    exe, model_dir = _dummy_install(tmp_path)
    plugin = Qwen3TTSPlugin(server_exe=exe, model_dir=model_dir, port=18098)

    calls: dict = {}

    class FakeProc:
        pid = 4242

        def __init__(self) -> None:
            self._code: int | None = None
            self.terminated = False

        def poll(self):
            return self._code

        def terminate(self):
            self.terminated = True
            self._code = 0

        def wait(self, timeout=None):
            self._code = 0
            return 0

        def kill(self):
            self._code = -9

    def fake_popen(cmd, **kwargs):
        calls["cmd"] = list(cmd)
        calls["kwargs"] = kwargs
        calls["proc"] = FakeProc()
        return calls["proc"]

    async def fake_healthy() -> bool:
        return True

    plugin.popen_factory = fake_popen  # type: ignore[method-assign]
    plugin._wait_until_healthy = fake_healthy  # type: ignore[method-assign]

    async def run():
        assert await plugin.start_server() is True
        assert plugin.status()["running"] is True
        await plugin.stop_server()

    asyncio.run(run())

    cmd = calls["cmd"]
    assert cmd[0] == str(exe)
    assert "-m" in cmd and "Qwen3-TTS-12Hz-1.7B-Base-Q4_K_M.gguf" in cmd[cmd.index("-m") + 1]
    assert "--mmproj" in cmd and "mmproj-Qwen3-TTS" in cmd[cmd.index("--mmproj") + 1]
    assert cmd[cmd.index("--port") + 1] == "18098"
    assert cmd[cmd.index("--host") + 1] == "127.0.0.1"
    # Verified on llama.cpp b13331: server defaults (4 slots x 32768 ctx)
    # abort in ggml_backend_sched_resize on first TTS generation; the
    # plugin must launch single-slot with a small context.
    assert cmd[cmd.index("-np") + 1] == "1"
    assert cmd[cmd.index("-c") + 1] == "4096"
    assert calls["proc"].terminated is True
    assert plugin.status()["running"] is False


# ── real end-to-end smoke (skip-guarded) ──────────────────────────────


@pytest.mark.skipif(
    not REAL_SMOKE,
    reason="real Qwen3-TTS smoke requires JARVIS_QWEN3_TTS_REAL=1 "
    "(local llama-server + GGUF weights; spawns a subprocess)",
)
def test_real_synthesize_then_sherpa_transcribe_roundtrip():
    from jarvis_one.plugins.stt_sherpa.plugin import SherpaSTTPlugin

    plugin = Qwen3TTSPlugin()
    status = plugin.status()
    if not status["available"]:
        pytest.skip(f"Qwen3-TTS install not available: {status['reason']}")

    async def run_roundtrip() -> dict:
        try:
            synth = await plugin._tool_synthesize(KNOWN_PHRASE)
            assert synth["success"] is True, synth.get("reason")
            assert synth["audio_b64"]
            assert synth["duration_seconds"] > 0.5
            sherpa = SherpaSTTPlugin()
            heard = await sherpa._tool_transcribe(synth["audio_b64"], format="wav")
            return {"synth": synth, "heard": heard}
        finally:
            await plugin.teardown()

    outcome = asyncio.run(run_roundtrip())
    synth, heard = outcome["synth"], outcome["heard"]
    # The WAV must be a well-formed real signal, not an error payload.
    raw = base64.b64decode(synth["audio_b64"])
    assert raw[:4] == b"RIFF" and raw[8:12] == b"WAVE"
    assert len(raw) > 10000
    if not heard.get("available"):
        pytest.skip(f"sherpa STT unavailable for transcription leg: {heard.get('reason')}")
    transcript = heard["text"].lower()
    expected = set(KNOWN_PHRASE.split())
    heard_words = set(transcript.replace(".", " ").replace(",", " ").split())
    print(f"\nQwen3-TTS phrase: {KNOWN_PHRASE!r}")
    print(f"sherpa transcript: {heard['text']!r} (duration={synth['duration_seconds']:.2f}s @ {synth['sample_rate']} Hz)")
    assert len(expected & heard_words) >= 6, (
        f"expected phrase {KNOWN_PHRASE!r}, got {heard['text']!r}"
    )

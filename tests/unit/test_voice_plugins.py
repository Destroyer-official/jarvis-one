"""Unit tests for the voice plugins (discovery, tool registration, fallbacks)."""

from __future__ import annotations

import asyncio

import numpy as np

from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.registry import PluginRegistry
from jarvis_one.platform.voice import AudioChunk, SAMPLE_RATE
from jarvis_one.plugins.stt_whisper.plugin import WhisperSTTPlugin
from jarvis_one.plugins.tts_kokoro.plugin import KokoroTTSPlugin
from jarvis_one.plugins.vad.plugin import VADPlugin


def make_context() -> PluginContext:
    return PluginContext(settings={"voice": {}}, events=EventBus())


def test_all_voice_plugins_are_discovered():
    reg = PluginRegistry(make_context())
    discovered = reg.discover()
    for name in ("stt_whisper", "tts_kokoro", "tts_spark", "wake_word", "vad"):
        assert name in discovered, f"{name} not discovered"


def test_voice_tools_are_declared():
    reg = PluginRegistry(make_context())
    reg.discover()

    expected = {
        "stt_whisper": {"stt.transcribe", "stt.start_listening", "stt.stop_listening"},
        "tts_kokoro": {"tts.speak", "tts.stop"},
        "wake_word": {"wake_word.start", "wake_word.stop", "wake_word.status"},
        "vad": {"vad.is_speech"},
    }
    for plugin_name, tools in expected.items():
        declared = {spec.name for spec in reg.plugins[plugin_name].tools()}
        assert tools <= declared, f"{plugin_name} missing {tools - declared}"


def test_whisper_transcribe_silence_without_setup():
    # transcribe() lazy-loads the configured model (local cache only by
    # default); silence must come back as empty text, never fake speech.
    # On a machine without the cached model it returns empty + unavailable
    # via _tool_transcribe instead — either way text stays empty here.
    plugin = WhisperSTTPlugin()
    audio = AudioChunk(samples=np.zeros(SAMPLE_RATE, dtype=np.float32))
    result = asyncio.run(plugin.transcribe(audio))
    assert result.text == ""
    assert result.is_final is True


def test_kokoro_synthesize_without_pipeline_returns_empty_audio():
    plugin = KokoroTTSPlugin()
    result = asyncio.run(plugin.synthesize("hello"))
    assert result.audio.size == 0
    assert result.sample_rate == SAMPLE_RATE


def test_vad_defaults_to_speech_when_model_missing():
    plugin = VADPlugin()
    chunk = AudioChunk(samples=np.zeros(512, dtype=np.float32))
    assert plugin.is_speech(chunk) is True


def test_wake_word_start_reports_unavailable_without_model():
    from jarvis_one.plugins.wake_word.plugin import WakeWordPlugin

    plugin = WakeWordPlugin()
    result = asyncio.run(plugin._tool_start(wake_words=["jarvis"], sensitivity=0.7))
    assert result["status"] == "unavailable"
    assert result["wake_words"] == ["jarvis"]
    assert plugin.sensitivity == 0.7


def test_kokoro_empty_audio_never_reports_playback():
    result = asyncio.run(KokoroTTSPlugin()._tool_speak("hello"))
    assert not result["available"] and not result["ok"] and result["reason"]

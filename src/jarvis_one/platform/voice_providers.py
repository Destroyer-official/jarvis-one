"""
Voice provider base classes.

Every STT, TTS, wake word, and VAD plugin subclasses these. Plugins are
discovered by PluginRegistry and exposed through the gateway/CLI.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, AsyncIterator, Optional

from jarvis_one.platform.voice import (
    AudioChunk,
    TranscriptionResult,
    SynthesisResult,
    VoiceConfig,
    SAMPLE_RATE,
)
from jarvis_one.platform.plugin import JarvisPlugin, PluginContext, ToolSpec


# ─────────────────────────────────────────────────────────────────────────────
# STT Provider
# ─────────────────────────────────────────────────────────────────────────────

class STTProvider(JarvisPlugin, ABC):
    """Speech-to-Text provider. Transcribes audio to text."""

    capabilities = ("stt",)

    @abstractmethod
    async def transcribe(self, audio: AudioChunk) -> TranscriptionResult:
        """Transcribe an audio chunk to text."""

    @abstractmethod
    async def transcribe_stream(
        self, chunks: AsyncIterator[AudioChunk]
    ) -> AsyncIterator[TranscriptionResult]:
        """Transcribe a stream of audio chunks, yielding partial/final results."""

    @abstractmethod
    async def start_listening(self, on_final: callable) -> None:
        """Start continuous microphone listening with VAD."""

    @abstractmethod
    async def stop_listening(self) -> None:
        """Stop continuous listening."""


# ─────────────────────────────────────────────────────────────────────────────
# TTS Provider
# ─────────────────────────────────────────────────────────────────────────────

class TTSProvider(JarvisPlugin, ABC):
    """Text-to-Speech provider. Synthesizes text to audio."""

    capabilities = ("tts",)

    @abstractmethod
    async def synthesize(self, text: str, voice: Optional[str] = None) -> SynthesisResult:
        """Synthesize text to audio."""

    @abstractmethod
    async def synthesize_stream(
        self, text_chunks: AsyncIterator[str], voice: Optional[str] = None
    ) -> AsyncIterator[SynthesisResult]:
        """Synthesize a stream of text chunks, yielding audio segments."""

    @abstractmethod
    async def speak(self, text: str, voice: Optional[str] = None) -> None:
        """Synthesize and play audio immediately."""

    @abstractmethod
    async def stop(self) -> None:
        """Stop any ongoing playback (for barge-in)."""


# ─────────────────────────────────────────────────────────────────────────────
# Wake Word Provider
# ─────────────────────────────────────────────────────────────────────────────

class WakeWordProvider(JarvisPlugin, ABC):
    """Wake word detection provider."""

    capabilities = ("wake_word",)

    @abstractmethod
    async def start(self, on_wake_word: callable) -> None:
        """Start listening for wake words."""

    @abstractmethod
    async def stop(self) -> None:
        """Stop listening."""


# ─────────────────────────────────────────────────────────────────────────────
# VAD Provider
# ─────────────────────────────────────────────────────────────────────────────

class VADProvider(JarvisPlugin, ABC):
    """Voice Activity Detection provider."""

    capabilities = ("vad",)

    @abstractmethod
    def is_speech(self, chunk: AudioChunk) -> bool:
        """Return True if the audio chunk contains speech."""

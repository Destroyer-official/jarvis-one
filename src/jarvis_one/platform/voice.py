"""
Voice provider interfaces for JARVIS ONE.

Defines the contracts that STT, TTS, wake word, and VAD plugins must implement.
All audio is handled as raw PCM float32 arrays at 16kHz (mono) unless noted.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Optional

# ─────────────────────────────────────────────────────────────────────────────
# Audio constants
# ─────────────────────────────────────────────────────────────────────────────

SAMPLE_RATE = 16000  # Hz
CHANNELS = 1  # mono
DTYPE = "float32"


@dataclass
class AudioChunk:
    """A chunk of raw PCM audio."""
    samples: "Any"  # numpy array of float32
    sample_rate: int = SAMPLE_RATE
    timestamp: float = 0.0
    is_speech: bool = False


@dataclass
class TranscriptionResult:
    """Result of speech-to-text."""
    text: str
    confidence: float = 0.0
    language: Optional[str] = None
    duration_seconds: float = 0.0
    is_final: bool = True


@dataclass
class SynthesisResult:
    """Result of text-to-speech."""
    audio: "Any"  # numpy array of float32 PCM
    sample_rate: int = SAMPLE_RATE
    duration_seconds: float = 0.0


@dataclass
class VoiceConfig:
    """Voice stack configuration."""
    enabled: bool = False
    wake_word: str = "jarvis"
    wake_words: list[str] = field(default_factory=lambda: ["jarvis", "computer"])
    wake_sensitivity: float = 0.8
    stt_provider: str = "whisper"  # whisper | spark
    tts_provider: str = "kokoro"  # kokoro | spark
    stt_model: str = "base"
    tts_model: str = None
    microphone_enabled: bool = False
    vad_enabled: bool = True
    vad_silence_threshold: float = 1.5  # seconds of silence to end speech
    barge_in: bool = True  # stop speaking when user talks

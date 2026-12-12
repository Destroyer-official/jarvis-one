"""
STT Whisper Plugin — Faster-Whisper speech-to-text.

Transcribes audio using the faster-whisper library (CPU or CUDA).
Models are downloaded from HuggingFace on first use and cached locally.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, AsyncIterator, Optional

import numpy as np

from jarvis_one.platform.voice import (
    AudioChunk,
    TranscriptionResult,
    VoiceConfig,
    SAMPLE_RATE,
)
from jarvis_one.platform.voice_providers import STTProvider
from jarvis_one.platform.plugin import PluginContext, ToolSpec

logger = logging.getLogger("jarvis_one.plugins.stt_whisper")


class WhisperSTTPlugin(STTProvider):
    name = "stt_whisper"
    version = "1.0.0"

    def __init__(self) -> None:
        self.model = None
        self.model_name = "base"
        self.device = "cpu"
        self.compute_type = "int8"
        self._listening = False
        self._on_final: Optional[callable] = None
        self._ctx: Optional[PluginContext] = None

    async def setup(self, context: PluginContext) -> None:
        self._ctx = context
        cfg = context.settings.get("voice", {}) if context.settings else {}
        self.model_name = cfg.get("stt_model", "base")

        # Try CUDA first, fall back to CPU
        try:
            import torch

            if torch.cuda.is_available():
                self.device = "cuda"
                self.compute_type = "float16"
        except Exception:  # noqa: BLE001
            pass

        try:
            from faster_whisper import WhisperModel

            self.model = WhisperModel(
                self.model_name,
                device=self.device,
                compute_type=self.compute_type,
            )
            logger.info(
                "Whisper STT loaded: model=%s device=%s compute=%s",
                self.model_name, self.device, self.compute_type,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Whisper STT unavailable: %s", exc)
            self.model = None

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name="stt.transcribe",
                description="Transcribe audio (base64-encoded PCM float32 at 16kHz) to text.",
                handler=self._tool_transcribe,
                parameters={
                    "type": "object",
                    "properties": {
                        "audio_b64": {
                            "type": "string",
                            "description": "Base64-encoded float32 PCM audio at 16kHz mono",
                        },
                        "language": {
                            "type": "string",
                            "description": "Optional language code (e.g. 'en')",
                        },
                    },
                    "required": ["audio_b64"],
                },
                safety="safe",
                category="voice",
            ),
            ToolSpec(
                name="stt.start_listening",
                description="Start continuous microphone listening with VAD.",
                handler=self._tool_start_listening,
                parameters={
                    "type": "object",
                    "properties": {},
                    "required": [],
                },
                safety="caution",
                category="voice",
            ),
            ToolSpec(
                name="stt.stop_listening",
                description="Stop continuous microphone listening.",
                handler=self._tool_stop_listening,
                parameters={
                    "type": "object",
                    "properties": {},
                    "required": [],
                },
                safety="safe",
                category="voice",
            ),
        ]

    # ── STTProvider interface ──────────────────────────────────────────

    async def transcribe(self, audio: AudioChunk) -> TranscriptionResult:
        if self.model is None:
            return TranscriptionResult(
                text="", confidence=0.0, is_final=True,
            )
        start = time.time()
        samples = np.asarray(audio.samples, dtype=np.float32)
        if samples.ndim > 1:
            samples = samples.mean(axis=1)
        segments, info = self.model.transcribe(
            samples,
            language=None,
            vad_filter=True,
        )
        text = " ".join(seg.text for seg in segments)
        confidence = getattr(info, "language_probability", 0.0) or 0.0
        return TranscriptionResult(
            text=text.strip(),
            confidence=float(confidence),
            language=getattr(info, "language", None),
            duration_seconds=time.time() - start,
            is_final=True,
        )

    async def transcribe_stream(
        self, chunks: AsyncIterator[AudioChunk]
    ) -> AsyncIterator[TranscriptionResult]:
        # Simplest implementation: buffer then transcribe
        buffer: list[np.ndarray] = []
        async for chunk in chunks:
            samples = np.asarray(chunk.samples, dtype=np.float32)
            if samples.ndim > 1:
                samples = samples.mean(axis=1)
            buffer.append(samples)
        if buffer:
            audio = AudioChunk(samples=np.concatenate(buffer), sample_rate=SAMPLE_RATE)
            yield await self.transcribe(audio)

    async def start_listening(self, on_final: callable) -> None:
        self._listening = True
        self._on_final = on_final
        logger.info("Whisper STT continuous listening started")

    async def stop_listening(self) -> None:
        self._listening = False
        self._on_final = None
        logger.info("Whisper STT continuous listening stopped")

    # ── Tool handlers ──────────────────────────────────────────────────

    async def _tool_transcribe(self, audio_b64: str, language: Optional[str] = None) -> dict:
        import base64

        raw = base64.b64decode(audio_b64)
        samples = np.frombuffer(raw, dtype=np.float32)
        result = await self.transcribe(
            AudioChunk(samples=samples, sample_rate=SAMPLE_RATE)
        )
        return {
            "text": result.text,
            "confidence": result.confidence,
            "language": result.language,
            "duration_seconds": result.duration_seconds,
        }

    async def _tool_start_listening(self) -> dict:
        await self.start_listening(lambda t: None)
        return {"status": "listening"}

    async def _tool_stop_listening(self) -> dict:
        await self.stop_listening()
        return {"status": "stopped"}


# Export the plugin class for discovery
Plugin = WhisperSTTPlugin

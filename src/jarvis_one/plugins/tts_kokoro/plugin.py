"""
TTS Kokoro Plugin — Kokoro ONNX text-to-speech.

Synthesizes text to audio using the Kokoro ONNX engine. CPU-friendly,
low-latency, good quality for local voice output.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, AsyncIterator, Optional

import numpy as np

from jarvis_one.platform.voice import (
    AudioChunk,
    SynthesisResult,
    VoiceConfig,
    SAMPLE_RATE,
)
from jarvis_one.platform.voice_providers import TTSProvider
from jarvis_one.platform.plugin import PluginContext, ToolSpec

logger = logging.getLogger("jarvis_one.plugins.tts_kokoro")


class KokoroTTSPlugin(TTSProvider):
    name = "tts_kokoro"
    version = "1.0.0"

    def __init__(self) -> None:
        self.pipeline = None
        self.model_path = None
        self.voice = "af_bella"  # default Kokoro voice
        self._playing = False
        self._stop_event = asyncio.Event()
        self._ctx: Optional[PluginContext] = None

    async def setup(self, context: PluginContext) -> None:
        self._ctx = context
        cfg = context.settings.get("voice", {}) if context.settings else {}
        self.model_path = cfg.get("tts_model")
        self.voice = cfg.get("kokoro_voice", "af_bella")

        try:
            from kokoro_onnx import Kokoro

            self.pipeline = Kokoro(
                model_path=self.model_path,
                voices_path=None,  # uses bundled voices
            )
            logger.info("Kokoro TTS loaded: model=%s voice=%s", self.model_path, self.voice)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Kokoro TTS unavailable: %s", exc)
            self.pipeline = None

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name="tts.speak",
                description="Synthesize text to speech and play it.",
                handler=self._tool_speak,
                parameters={
                    "type": "object",
                    "properties": {
                        "text": {
                            "type": "string",
                            "description": "Text to synthesize",
                        },
                        "voice": {
                            "type": "string",
                            "description": "Optional voice name (e.g. 'af_bella')",
                        },
                    },
                    "required": ["text"],
                },
                safety="safe",
                category="voice",
            ),
            ToolSpec(
                name="tts.stop",
                description="Stop any ongoing TTS playback (barge-in).",
                handler=self._tool_stop,
                parameters={
                    "type": "object",
                    "properties": {},
                    "required": [],
                },
                safety="safe",
                category="voice",
            ),
        ]

    # ── TTSProvider interface ──────────────────────────────────────────

    async def synthesize(self, text: str, voice: Optional[str] = None) -> SynthesisResult:
        if self.pipeline is None:
            return SynthesisResult(audio=np.array([], dtype=np.float32), sample_rate=SAMPLE_RATE)
        start = time.time()
        voice_name = voice or self.voice
        try:
            # Kokoro ONNX returns (samples, sample_rate)
            samples, sr = self.pipeline.create(text, voice=voice_name, speed=1.0, lang="en-us")
            samples = np.asarray(samples, dtype=np.float32)
            if samples.ndim > 1:
                samples = samples.mean(axis=1)
            # Resample to 16kHz if needed
            if sr != SAMPLE_RATE:
                import torch
                import torchaudio

                tensor = torch.from_numpy(samples).unsqueeze(0)
                resampled = torchaudio.transforms.Resample(sr, SAMPLE_RATE)(tensor)
                samples = resampled.squeeze(0).numpy().astype(np.float32)
                sr = SAMPLE_RATE
            return SynthesisResult(
                audio=samples,
                sample_rate=sr,
                duration_seconds=len(samples) / sr,
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("Kokoro synthesis failed: %s", exc)
            return SynthesisResult(audio=np.array([], dtype=np.float32), sample_rate=SAMPLE_RATE)

    async def synthesize_stream(
        self, text_chunks: AsyncIterator[str], voice: Optional[str] = None
    ) -> AsyncIterator[SynthesisResult]:
        async for text in text_chunks:
            yield await self.synthesize(text, voice=voice)

    async def speak(self, text: str, voice: Optional[str] = None) -> None:
        result = await self.synthesize(text, voice=voice)
        await self._play_audio(result.audio, result.sample_rate)

    async def stop(self) -> None:
        self._stop_event.set()
        self._playing = False

    # ── playback ───────────────────────────────────────────────────────

    async def _play_audio(self, samples: np.ndarray, sample_rate: int) -> None:
        if len(samples) == 0:
            return
        try:
            import sounddevice as sd

            self._playing = True
            self._stop_event.clear()

            loop = asyncio.get_event_loop()

            def _blocking_play():
                sd.play(samples, samplerate=sample_rate)
                sd.wait()

            await loop.run_in_executor(None, _blocking_play)
        except Exception as exc:  # noqa: BLE001
            logger.error("Audio playback failed: %s", exc)
        finally:
            self._playing = False
            self._stop_event.clear()

    # ── Tool handlers ──────────────────────────────────────────────────

    async def _tool_speak(self, text: str, voice: Optional[str] = None) -> dict:
        await self.speak(text, voice=voice)
        return {"status": "spoken", "text": text[:100]}

    async def _tool_stop(self) -> dict:
        await self.stop()
        return {"status": "stopped"}


# Export the plugin class for discovery
Plugin = KokoroTTSPlugin

"""
TTS Spark Plugin — Spark-TTS voice cloning via HTTP service.

Spark-TTS runs as an isolated Python 3.12 + CUDA service (see vendor/Spark-TTS).
This plugin is a client adapter that calls the Spark-TTS HTTP API for
high-quality zero-shot voice cloning.

Service endpoints (assumed port 8101):
  POST /tts    — synthesize text to audio
  GET  /health — health check
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, AsyncIterator, Optional

import numpy as np
import httpx

from jarvis_one.platform.voice import (
    AudioChunk,
    SynthesisResult,
    VoiceConfig,
    SAMPLE_RATE,
)
from jarvis_one.platform.voice_providers import TTSProvider
from jarvis_one.platform.plugin import PluginContext, ToolSpec

logger = logging.getLogger("jarvis_one.plugins.tts_spark")


class SparkTTSPlugin(TTSProvider):
    name = "tts_spark"
    version = "1.0.0"

    def __init__(self) -> None:
        self.service_url = "http://127.0.0.1:8101"
        self.voice = None  # no voice cloning by default
        self._client: Optional[httpx.AsyncClient] = None
        self._ctx: Optional[PluginContext] = None
        self._available = False

    async def setup(self, context: PluginContext) -> None:
        self._ctx = context
        cfg = context.settings.get("voice", {}) if context.settings else {}
        self.service_url = cfg.get("spark_service_url", "http://127.0.0.1:8101")
        self.voice = cfg.get("spark_voice")
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(30.0))

        # Check if the Spark-TTS service is available
        try:
            resp = await self._client.get(f"{self.service_url}/health", timeout=3.0)
            self._available = resp.status_code == 200
        except Exception:  # noqa: BLE001
            self._available = False

        if self._available:
            logger.info("Spark-TTS service available at %s", self.service_url)
        else:
            logger.warning(
                "Spark-TTS service not available at %s (will fall back to kokoro)",
                self.service_url,
            )

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name="tts.spark_speak",
                description="Synthesize text with Spark-TTS voice cloning (requires service).",
                handler=self._tool_speak,
                parameters={
                    "type": "object",
                    "properties": {
                        "text": {
                            "type": "string",
                            "description": "Text to synthesize",
                        },
                        "voice_sample_b64": {
                            "type": "string",
                            "description": "Base64-encoded reference audio for voice cloning",
                        },
                    },
                    "required": ["text"],
                },
                safety="safe",
                category="voice",
            ),
        ]

    # ── TTSProvider interface ──────────────────────────────────────────

    async def synthesize(self, text: str, voice: Optional[str] = None) -> SynthesisResult:
        if not self._available or self._client is None:
            return SynthesisResult(audio=np.array([], dtype=np.float32), sample_rate=SAMPLE_RATE)
        start = time.time()
        try:
            resp = await self._client.post(
                f"{self.service_url}/tts",
                json={
                    "text": text,
                    "voice": voice or self.voice,
                },
            )
            resp.raise_for_status()
            data = resp.json()
            audio_b64 = data.get("audio_b64", "")
            import base64

            raw = base64.b64decode(audio_b64)
            samples = np.frombuffer(raw, dtype=np.float32)
            sr = data.get("sample_rate", SAMPLE_RATE)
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
            logger.error("Spark-TTS synthesis failed: %s", exc)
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
        pass  # HTTP service playback is fire-and-forget

    async def _play_audio(self, samples: np.ndarray, sample_rate: int) -> None:
        if len(samples) == 0:
            return
        try:
            import sounddevice as sd

            sd.play(samples, samplerate=sample_rate)
            sd.wait()
        except Exception as exc:  # noqa: BLE001
            logger.error("Spark-TTS playback failed: %s", exc)

    # ── Tool handlers ──────────────────────────────────────────────────

    async def _tool_speak(
        self, text: str, voice_sample_b64: Optional[str] = None
    ) -> dict:
        await self.speak(text)
        return {
            "status": "spoken",
            "text": text[:100],
            "service": "spark_tts",
            "available": self._available,
        }


# Export the plugin class for discovery
Plugin = SparkTTSPlugin

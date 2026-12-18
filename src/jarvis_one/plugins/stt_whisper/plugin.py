"""
STT Whisper Plugin — Faster-Whisper speech-to-text.

Transcribes audio using the faster-whisper library (CPU or CUDA).
The model loads lazily on first transcription and, by default, only
from the local Hugging Face cache (`local_files_only=True`); set
`JARVIS_ALLOW_MODEL_DOWNLOAD=1` (or `voice.allow_model_download: true`)
to opt in to downloading. Model selection: `voice.stt_model`, else the
`JARVIS_WHISPER_MODEL` environment variable, else "base".
"""

from __future__ import annotations

import asyncio
import gc
import logging
import os
import threading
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
        self.allow_model_download = False
        self._load_error: Optional[str] = None
        self._load_lock = threading.Lock()
        self._listening = False
        self._on_final: Optional[callable] = None
        self._ctx: Optional[PluginContext] = None

    async def setup(self, context: PluginContext) -> None:
        self._ctx = context
        settings = context.settings or {}
        cfg = dict(settings.get("voice") or {})
        cfg.update(dict(settings.get("stt_whisper") or {}))
        self.model_name = (
            os.environ.get("JARVIS_WHISPER_MODEL")
            or str(cfg.get("stt_model") or "base")
        )
        env_allow = os.environ.get("JARVIS_ALLOW_MODEL_DOWNLOAD", "").strip().lower()
        self.allow_model_download = bool(cfg.get("allow_model_download")) or env_allow in {"1", "true", "yes", "on"}

        # Try CUDA first, fall back to CPU (device detection only; the
        # model itself loads lazily on first transcription).
        try:
            import torch

            if torch.cuda.is_available():
                self.device = "cuda"
                self.compute_type = "float16"
        except Exception:  # noqa: BLE001
            pass

        logger.info(
            "Whisper STT ready (lazy): model=%s device=%s downloads=%s",
            self.model_name, self.device, "allowed" if self.allow_model_download else "local-only",
        )

    def unload(self) -> bool:
        """Release the loaded Whisper model from RAM/VRAM."""
        with self._load_lock:
            had = self.model is not None
            old = self.model
            self.model = None
            del old
        if had:
            gc.collect()
            logger.info("Unloaded Whisper STT model to free RAM")
        return had

    async def teardown(self) -> None:
        self.unload()
        self._listening = False
        self._on_final = None
        self._load_error = None

    def _ensure_model(self) -> bool:
        if self.model is not None:
            return True
        with self._load_lock:
            if self.model is not None:
                return True
            try:
                from faster_whisper import WhisperModel
            except Exception as exc:  # noqa: BLE001
                self._load_error = (
                    f"faster-whisper model {self.model_name!r} unavailable locally "
                    f"(local_files_only={not self.allow_model_download}): {exc}"
                )
                logger.warning("Whisper STT unavailable: %s", self._load_error)
                self.model = None
                return False
            try:
                from jarvis_one.platform.chat_backends import (
                    register_external_model,
                    release_loaded_ggufs,
                )

                register_external_model(self)
                release_loaded_ggufs()
            except Exception:  # noqa: BLE001
                pass
            try:
                self.model = WhisperModel(
                    self.model_name,
                    device=self.device,
                    compute_type=self.compute_type,
                    local_files_only=not self.allow_model_download,
                )
                self._load_error = None
                logger.info(
                    "Whisper STT loaded: model=%s device=%s compute=%s",
                    self.model_name, self.device, self.compute_type,
                )
                return True
            except Exception as exc:  # noqa: BLE001
                self._load_error = (
                    f"faster-whisper model {self.model_name!r} unavailable locally "
                    f"(local_files_only={not self.allow_model_download}): {exc}"
                )
                logger.warning("Whisper STT unavailable: %s", self._load_error)
                self.model = None
                return False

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

    def _transcribe_sync(
        self, samples: np.ndarray, language: Optional[str] = None
    ) -> tuple[str, float, Optional[str]]:
        if not self._ensure_model():
            return "", 0.0, None
        segments, info = self.model.transcribe(
            samples,
            language=language,
            vad_filter=True,
        )
        text = " ".join(seg.text for seg in segments)
        confidence = getattr(info, "language_probability", 0.0) or 0.0
        return text.strip(), float(confidence), getattr(info, "language", None)

    async def transcribe(self, audio: AudioChunk, language: Optional[str] = None) -> TranscriptionResult:
        start = time.time()
        samples = np.asarray(audio.samples, dtype=np.float32)
        if samples.ndim > 1:
            samples = samples.mean(axis=1)
        text, confidence, detected_lang = await asyncio.to_thread(
            self._transcribe_sync, samples, language
        )
        return TranscriptionResult(
            text=text,
            confidence=confidence,
            language=detected_lang,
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
        import io

        raw = base64.b64decode(audio_b64)
        if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WAVE":
            import soundfile as sf

            audio_arr, sr = sf.read(io.BytesIO(raw), dtype="float32", always_2d=True)
            samples = audio_arr.mean(axis=1) if audio_arr.shape[1] > 1 else audio_arr[:, 0]
            if int(sr) != SAMPLE_RATE and samples.size > 0:
                duration = samples.size / float(sr)
                n_out = max(1, int(round(duration * SAMPLE_RATE)))
                samples = np.interp(
                    np.linspace(0.0, duration, num=n_out, endpoint=False),
                    np.linspace(0.0, duration, num=samples.size, endpoint=False),
                    samples,
                ).astype(np.float32)
        else:
            samples = np.frombuffer(raw, dtype=np.float32)
        result = await self.transcribe(
            AudioChunk(samples=samples, sample_rate=SAMPLE_RATE),
            language=language,
        )
        loaded = self.model is not None
        return {
            "available": loaded,
            "reason": None if loaded else self._load_error,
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

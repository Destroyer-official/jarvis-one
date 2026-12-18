"""
VAD Plugin — Silero Voice Activity Detection.

Detects whether audio chunks contain speech using the Silero VAD model
(loaded via torchaudio / torch hub).
"""

from __future__ import annotations

import logging
from typing import Any, Optional

import numpy as np
import torch

try:
    import torchaudio
except Exception:  # noqa: BLE001 — only needed for resampling; voice extra
    torchaudio = None

from jarvis_one.platform.voice import AudioChunk, SAMPLE_RATE
from jarvis_one.platform.voice_providers import VADProvider
from jarvis_one.platform.plugin import PluginContext, ToolSpec

logger = logging.getLogger("jarvis_one.plugins.vad")


class VADPlugin(VADProvider):
    name = "vad"
    version = "1.0.0"

    def __init__(self) -> None:
        self.model = None
        self.utils = None
        self.sample_rate = SAMPLE_RATE
        self.threshold = 0.5
        self._ctx: Optional[PluginContext] = None

    async def setup(self, context: PluginContext) -> None:
        self._ctx = context
        cfg = context.settings.get("voice", {}) if context.settings else {}
        self.threshold = cfg.get("vad_threshold", 0.5)

        try:
            # Silero VAD via torch hub (trust_repo=True prevents interactive input() prompt hang)
            self.model, self.utils = torch.hub.load(
                repo_or_dir="snakers4/silero-vad",
                model="silero_vad",
                force_reload=False,
                onnx=False,
                trust_repo=True,
            )
            logger.info("Silero VAD loaded")
        except Exception as exc:  # noqa: BLE001
            logger.warning("Silero VAD unavailable: %s", exc)
            self.model = None

    def tools(self) -> list:
        from jarvis_one.platform.plugin import ToolSpec

        return [
            ToolSpec(
                name="vad.is_speech",
                description="Check if audio (base64-encoded float32 PCM at 16kHz) contains speech.",
                handler=self._tool_is_speech,
                parameters={
                    "type": "object",
                    "properties": {
                        "audio_b64": {
                            "type": "string",
                            "description": "Base64-encoded float32 PCM audio at 16kHz mono",
                        },
                    },
                    "required": ["audio_b64"],
                },
                safety="safe",
                category="voice",
            ),
        ]

    # ── VADProvider interface ──────────────────────────────────────────

    def is_speech(self, chunk: AudioChunk) -> bool:
        if self.model is None:
            return True  # assume speech if VAD unavailable
        try:
            samples = np.asarray(chunk.samples, dtype=np.float32)
            if samples.ndim > 1:
                samples = samples.mean(axis=1)
            if samples.size == 0:
                return False
            tensor = torch.from_numpy(np.ascontiguousarray(samples)).unsqueeze(0)
            # Silero expects 16kHz
            if chunk.sample_rate != SAMPLE_RATE and torchaudio is not None:
                resampled = torchaudio.transforms.Resample(chunk.sample_rate, SAMPLE_RATE)(tensor)
                tensor = resampled
            win = 512
            if tensor.shape[1] < win:
                tensor = torch.nn.functional.pad(tensor, (0, win - tensor.shape[1]))
            reset_fn = getattr(self.model, "reset_states", None)
            if callable(reset_fn):
                reset_fn()
            max_score = 0.0
            with torch.no_grad():
                n = int(tensor.shape[1])
                for start in range(0, n, win):
                    frame = tensor[:, start : start + win]
                    if frame.shape[1] < win:
                        frame = torch.nn.functional.pad(frame, (0, win - frame.shape[1]))
                    prob = float(self.model(frame, SAMPLE_RATE).item())
                    if prob > max_score:
                        max_score = prob
                        if max_score > self.threshold:
                            return True
            return max_score > self.threshold
        except Exception as exc:  # noqa: BLE001
            logger.debug("VAD check failed: %s", exc)
            return False

    # ── Tool handlers ──────────────────────────────────────────────────

    async def _tool_is_speech(self, audio_b64: str) -> dict:
        import base64

        raw = base64.b64decode(audio_b64)
        samples = np.frombuffer(raw, dtype=np.float32)
        result = self.is_speech(AudioChunk(samples=samples, sample_rate=SAMPLE_RATE))
        return {"is_speech": result}


# Export the plugin class for discovery
Plugin = VADPlugin

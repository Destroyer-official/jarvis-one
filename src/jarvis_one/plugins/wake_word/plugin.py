"""
Wake Word Plugin — OpenWakeWord always-on detection.

Detects wake words (default: "jarvis", "computer") using OpenWakeWord.
Runs in a background thread and fires a callback when detected.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Any, Optional

import numpy as np
import sounddevice as sd

from jarvis_one.platform.voice import AudioChunk, SAMPLE_RATE
from jarvis_one.platform.voice_providers import WakeWordProvider
from jarvis_one.platform.plugin import PluginContext, ToolSpec

logger = logging.getLogger("jarvis_one.plugins.wake_word")


class WakeWordPlugin(WakeWordProvider):
    name = "wake_word"
    version = "1.0.0"

    def __init__(self) -> None:
        self.model = None
        self.wake_words = ["jarvis", "computer"]
        self.sensitivity = 0.8
        self.sample_rate = SAMPLE_RATE
        self.chunk_size = 1280  # 80ms at 16kHz
        self._listening = False
        self._thread: Optional[threading.Thread] = None
        self._on_wake_word: Optional[callable] = None
        self._ctx: Optional[Any] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    async def setup(self, context: Any) -> None:
        self._ctx = context
        cfg = context.settings.get("voice", {}) if context.settings else {}
        self.wake_words = cfg.get("wake_words", ["jarvis", "computer"])
        self.sensitivity = cfg.get("wake_sensitivity", 0.8)

        try:
            from openwakeword.model import Model

            self.model = Model(
                wakeword_models=[],
                inference_framework="onnx",
            )
            available = list(self.model.models.keys())
            logger.info("OpenWakeWord loaded: %s", available)
        except Exception as exc:  # noqa: BLE001
            logger.warning("OpenWakeWord unavailable: %s", exc)
            self.model = None

    def tools(self) -> list:
        from jarvis_one.platform.plugin import ToolSpec

        return [
            ToolSpec(
                name="wake_word.start",
                description="Start wake word detection.",
                handler=self._tool_start,
                parameters={"type": "object", "properties": {}, "required": []},
                safety="caution",
                category="voice",
            ),
            ToolSpec(
                name="wake_word.stop",
                description="Stop wake word detection.",
                handler=self._tool_stop,
                parameters={"type": "object", "properties": {}, "required": []},
                safety="safe",
                category="voice",
            ),
            ToolSpec(
                name="wake_word.status",
                description="Check wake word detection status.",
                handler=self._tool_status,
                parameters={"type": "object", "properties": {}, "required": []},
                safety="safe",
                category="voice",
            ),
        ]

    # ── WakeWordProvider interface ─────────────────────────────────────

    async def start(self, on_wake_word: callable) -> None:
        self._on_wake_word = on_wake_word
        self._listening = True
        self._loop = asyncio.get_running_loop()
        self._thread = threading.Thread(target=self._listen_loop, daemon=True)
        self._thread.start()
        logger.info("Wake word detection started: %s", self.wake_words)

    async def stop(self) -> None:
        self._listening = False
        if self._thread:
            self._thread.join(timeout=2.0)
        logger.info("Wake word detection stopped")

    # ── listen loop ────────────────────────────────────────────────────

    def _listen_loop(self) -> None:
        try:
            with sd.InputStream(
                samplerate=self.sample_rate,
                channels=1,
                dtype="float32",
                blocksize=self.chunk_size,
            ) as stream:
                while self._listening:
                    samples, _ = stream.read(self.chunk_size)
                    samples = samples.flatten().astype(np.float32)
                    if self.model is None:
                        time.sleep(0.1)
                        continue
                    try:
                        predictions = self.model.predict(samples)
                        for name, score in predictions.items():
                            if score > self.sensitivity and name in self.wake_words:
                                logger.info("Wake word detected: %s (score=%.2f)", name, score)
                                if self._on_wake_word and self._loop:
                                    asyncio.run_coroutine_threadsafe(
                                        self._on_wake_word(name), self._loop
                                    )
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("Wake word predict error: %s", exc)
        except Exception as exc:  # noqa: BLE001
            logger.error("Wake word listen loop failed: %s", exc)

    # ── Tool handlers ──────────────────────────────────────────────────

    async def _tool_start(self) -> dict:
        await self.start(lambda name: None)
        return {"status": "listening", "wake_words": self.wake_words}

    async def _tool_stop(self) -> dict:
        await self.stop()
        return {"status": "stopped"}

    async def _tool_status(self) -> dict:
        return {
            "listening": self._listening,
            "available": self.model is not None,
            "wake_words": self.wake_words,
        }


# Export the plugin class for discovery
Plugin = WakeWordPlugin

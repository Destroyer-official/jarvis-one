"""
Wake Word Plugin — OpenWakeWord always-on detection.

Detects wake words (default: "jarvis", "computer") using OpenWakeWord.
Runs in a background thread and fires a callback when detected.

Models are shipped with OpenWakeWord on first download. To stay offline-first
they are only downloaded when ``voice.wake_word_auto_download`` is enabled;
otherwise the plugin reports itself as unavailable instead of crashing.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import threading
import time
from pathlib import Path
from typing import Any, Optional

import numpy as np

try:
    import sounddevice as sd
except Exception:  # noqa: BLE001 — audio device stack is a voice extra
    sd = None

from jarvis_one.platform.voice import AudioChunk, SAMPLE_RATE
from jarvis_one.platform.voice_providers import WakeWordProvider
from jarvis_one.platform.plugin import PluginContext, ToolSpec

logger = logging.getLogger("jarvis_one.plugins.wake_word")


class WakeWordPlugin(WakeWordProvider):
    name = "wake_word"
    version = "1.1.0"

    def __init__(self) -> None:
        self.model = None
        self.wake_words = ["jarvis", "computer"]
        self.sensitivity = 0.8
        self.auto_download = False
        self.available_models: list[str] = []
        self.error: Optional[str] = None
        self.sample_rate = SAMPLE_RATE
        self.chunk_size = 1280  # 80ms at 16kHz
        self._listening = False
        self._run_token: Optional[object] = None
        self._thread: Optional[threading.Thread] = None
        self._on_wake_word: Optional[callable] = None
        self._ctx: Optional[Any] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    async def setup(self, context: Any) -> None:
        self._ctx = context
        cfg = context.settings.get("voice", {}) if context.settings else {}
        self.wake_words = list(cfg.get("wake_words", ["jarvis", "computer"]))
        self.sensitivity = float(cfg.get("wake_sensitivity", 0.8))
        self.auto_download = bool(cfg.get("wake_word_auto_download", False))

        if sd is None:
            self.error = "sounddevice is not installed (install requirements/voice.txt)"
            logger.warning(self.error)
            return

        try:
            import openwakeword  # noqa: PLC0415 - optional dependency
            from openwakeword.model import Model  # noqa: PLC0415

            resources = Path(openwakeword.__file__).parent / "resources" / "models"
            has_models = resources.exists() and any(resources.glob("*.onnx"))

            if not has_models:
                if not self.auto_download:
                    self.error = (
                        "OpenWakeWord models are not downloaded; set "
                        "voice.wake_word_auto_download=true or run "
                        "`python -m openwakeword.utils.download_models`"
                    )
                    logger.warning(self.error)
                    return
                from openwakeword.utils import download_models  # noqa: PLC0415

                logger.info("Downloading OpenWakeWord models...")
                download_models()

            # Empty list loads every locally available pretrained model.
            self.model = Model(inference_framework="onnx")
            self.available_models = list(self.model.models.keys())
            matched = [w for w in self.wake_words if w in self.available_models]
            if not matched and self.available_models:
                logger.warning(
                    "Requested wake words %s not found; using available models %s",
                    self.wake_words,
                    self.available_models,
                )
                self.wake_words = self.available_models
            elif matched:
                self.wake_words = matched
            self.error = None
            logger.info("OpenWakeWord loaded: %s", self.available_models)
        except Exception as exc:  # noqa: BLE001
            self.error = f"OpenWakeWord unavailable: {exc}"
            logger.warning(self.error)
            self.model = None

    def tools(self) -> list:
        return [
            ToolSpec(
                name="wake_word.start",
                description="Start wake word detection.",
                handler=self._tool_start,
                parameters={
                    "type": "object",
                    "properties": {
                        "wake_words": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Wake words to listen for",
                        },
                        "sensitivity": {
                            "type": "number",
                            "description": "Detection threshold 0..1 (default from config)",
                        },
                    },
                    "required": [],
                },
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
        if self.model is None:
            raise RuntimeError(self.error or "OpenWakeWord model is not available")
        if self._listening:
            return
        self._on_wake_word = on_wake_word
        self._listening = True
        self._loop = asyncio.get_running_loop()
        # Each run gets its own token: a previous loop thread that is still
        # blocked in stream.read() when stop()/start() happens sees the
        # token change and exits instead of joining the new run's loop.
        self._run_token = object()
        self._thread = threading.Thread(
            target=self._listen_loop, args=(self._run_token,), daemon=True
        )
        self._thread.start()
        logger.info("Wake word detection started: %s", self.wake_words)

    async def stop(self) -> None:
        self._listening = False
        self._run_token = None
        if self._thread:
            thread = self._thread
            thread.join(timeout=2.0)
            if not thread.is_alive():
                self._thread = None
            # Otherwise keep the reference: the thread is still blocked
            # (e.g. in stream.read) and a later stop() must be able to
            # re-join it rather than orphaning it.
        logger.info("Wake word detection stopped")

    # ── listen loop ────────────────────────────────────────────────────

    def _dispatch_wake_word(self, name: str) -> None:
        """Invoke the wake callback from the listen thread.

        Supports both sync callbacks (e.g. the no-op passed by
        ``_tool_start``) and async callbacks (scheduled on the event loop
        captured by ``start``). A failing callback is logged and isolated
        so it cannot abort processing of the remaining predictions.
        """
        callback = self._on_wake_word
        if callback is None:
            return
        try:
            result = callback(name)
        except Exception:  # noqa: BLE001
            logger.exception("Wake word callback failed for %s", name)
            return
        if not inspect.isawaitable(result):
            return
        if self._loop is not None and self._loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(result, self._loop)
                return
            except Exception:  # noqa: BLE001
                logger.exception("Wake word callback scheduling failed for %s", name)
        # Loop gone/unrunnable: close the coroutine so it is not leaked
        # as a "coroutine was never awaited" warning.
        close = getattr(result, "close", None)
        if callable(close):
            close()

    def _listen_loop(self, run_token: Optional[object] = None) -> None:
        if run_token is None:
            run_token = self._run_token
        if sd is None:
            logger.error("sounddevice is not installed; wake word listener cannot start")
            if self._run_token is run_token:
                self._listening = False
            return
        try:
            with sd.InputStream(
                samplerate=self.sample_rate,
                channels=1,
                dtype="float32",
                blocksize=self.chunk_size,
            ) as stream:
                while self._listening and self._run_token is run_token:
                    samples, _ = stream.read(self.chunk_size)
                    samples = (samples.flatten() * 32767).astype(np.int16)
                    if self.model is None:
                        time.sleep(0.1)
                        continue
                    try:
                        predictions = self.model.predict(samples)
                        for name, score in predictions.items():
                            if score > self.sensitivity and name in self.wake_words:
                                logger.info("Wake word detected: %s (score=%.2f)", name, score)
                                self._dispatch_wake_word(name)
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("Wake word predict error: %s", exc)
        except Exception as exc:  # noqa: BLE001
            logger.error("Wake word listen loop failed: %s", exc)
            if self._run_token is run_token:
                self._listening = False

    # ── Tool handlers ──────────────────────────────────────────────────

    async def _tool_start(
        self,
        wake_words: Optional[list[str]] = None,
        sensitivity: Optional[float] = None,
    ) -> dict:
        if wake_words:
            self.wake_words = list(wake_words)
        if sensitivity is not None:
            self.sensitivity = float(sensitivity)
        try:
            await self.start(lambda name: None)
        except RuntimeError as exc:
            return {
                "status": "unavailable",
                "error": str(exc),
                "available_models": self.available_models,
                "wake_words": self.wake_words,
            }
        return {"status": "listening", "wake_words": self.wake_words}

    async def _tool_stop(self) -> dict:
        await self.stop()
        return {"status": "stopped"}

    async def _tool_status(self) -> dict:
        return {
            "listening": self._listening,
            "available": self.model is not None,
            "wake_words": self.wake_words,
            "available_models": self.available_models,
            "sensitivity": self.sensitivity,
            "error": self.error,
        }


# Export the plugin class for discovery
Plugin = WakeWordPlugin

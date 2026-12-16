"""Tests for the wake_word plugin with fake sounddevice / OpenWakeWord.

The host may or may not have the real ``sounddevice``/``openwakeword``
packages installed, so nothing here touches real audio hardware or the
real model: the plugin module's ``sd`` global and the ``openwakeword``
sys.modules entries are stubbed per test (monkeypatch restores them).
"""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
import time
import types
from pathlib import Path

import numpy as np
import pytest

import jarvis_one.plugins.wake_word.plugin as wake_module
from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.plugins.wake_word.plugin import WakeWordPlugin

WAKE_LOGGER = "jarvis_one.plugins.wake_word"


# ── fakes ─────────────────────────────────────────────────────────────────

class FakeModel:
    """Stand-in for openwakeword's Model: scripted predictions."""

    def __init__(self, script=None, default=None, models=None):
        self.models = models if models is not None else {"jarvis": object(), "computer": object()}
        self._script = list(script or [])
        self._default = default if default is not None else {"jarvis": 0.0, "computer": 0.0}
        self.predict_calls = 0
        self.seen_samples: list[tuple[object, tuple]] = []
        self._lock = threading.Lock()

    def predict(self, samples):
        with self._lock:
            self.predict_calls += 1
            self.seen_samples.append((samples.dtype, samples.shape))
            if self._script:
                return self._script.pop(0)
            return dict(self._default)


def make_fake_sd(*, block_first_stream: bool = False):
    """Return a fake ``sounddevice`` namespace with recording streams."""
    streams: list = []
    entered = threading.Event()
    release = threading.Event()

    class FakeStream:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.reads = 0
            self._index = len(streams)
            streams.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, size):
            self.reads += 1
            if block_first_stream and self._index == 0 and self.reads == 1:
                entered.set()
                release.wait(timeout=10)
            time.sleep(0.001)
            return np.zeros((size, 1), dtype=np.float32), False

    namespace = types.SimpleNamespace(
        InputStream=FakeStream, streams=streams, entered=entered, release=release
    )
    return namespace


def make_ow_model_class(models=None, fail_with: str | None = None):
    instances: list = []

    class FakeOWModel:
        def __init__(self, inference_framework=None):
            if fail_with is not None:
                raise RuntimeError(fail_with)
            self.inference_framework = inference_framework
            self.models = models if models is not None else {"jarvis": 1, "computer": 2}
            instances.append(self)

        def predict(self, samples):  # pragma: no cover - exercised via FakeModel instead
            return {"jarvis": 0.0}

    FakeOWModel.instances = instances
    return FakeOWModel


def install_fake_openwakeword(monkeypatch, tmp_path, model_cls, *, with_models=True, download=None):
    pkg_dir = Path(tmp_path) / "openwakeword"
    resources = pkg_dir / "resources" / "models"
    resources.mkdir(parents=True)
    if with_models:
        (resources / "jarvis.onnx").touch()

    fake_pkg = types.ModuleType("openwakeword")
    fake_pkg.__file__ = str(pkg_dir / "__init__.py")
    fake_pkg.__path__ = [str(pkg_dir)]

    fake_model_mod = types.ModuleType("openwakeword.model")
    fake_model_mod.Model = model_cls
    fake_pkg.model = fake_model_mod

    monkeypatch.setitem(sys.modules, "openwakeword", fake_pkg)
    monkeypatch.setitem(sys.modules, "openwakeword.model", fake_model_mod)

    if download is not None:
        fake_utils = types.ModuleType("openwakeword.utils")
        fake_utils.download_models = download
        fake_pkg.utils = fake_utils
        monkeypatch.setitem(sys.modules, "openwakeword.utils", fake_utils)
    return resources


def make_context(voice: dict | None = None) -> PluginContext:
    return PluginContext(settings={"voice": voice or {}}, events=EventBus())


async def wait_until(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.005)
    return bool(predicate())


def plugin_with_fake_model(monkeypatch, model: FakeModel, *, wake_words=("jarvis",), sensitivity=0.8):
    fake_sd = make_fake_sd()
    monkeypatch.setattr(wake_module, "sd", fake_sd)
    plugin = WakeWordPlugin()
    plugin.model = model
    plugin.wake_words = list(wake_words)
    plugin.sensitivity = sensitivity
    plugin.error = None
    return plugin, fake_sd


# ── setup() paths ─────────────────────────────────────────────────────────

def test_setup_without_sounddevice_records_error_and_applies_config(monkeypatch):
    monkeypatch.setattr(wake_module, "sd", None)
    plugin = WakeWordPlugin()

    asyncio.run(
        plugin.setup(
            make_context({"wake_words": ["hey jarvis"], "wake_sensitivity": 0.42})
        )
    )

    assert plugin.error is not None
    assert "sounddevice is not installed" in plugin.error
    assert plugin.model is None
    assert plugin.wake_words == ["hey jarvis"]
    assert plugin.sensitivity == 0.42


def test_setup_without_openwakeword_records_error(monkeypatch):
    monkeypatch.setattr(wake_module, "sd", types.SimpleNamespace(InputStream=object))
    monkeypatch.setitem(sys.modules, "openwakeword", None)
    monkeypatch.setitem(sys.modules, "openwakeword.model", None)
    plugin = WakeWordPlugin()

    asyncio.run(plugin.setup(make_context()))

    assert plugin.error is not None
    assert plugin.error.startswith("OpenWakeWord unavailable:")
    assert plugin.model is None


def test_setup_with_fake_openwakeword_loads_and_filters_wake_words(monkeypatch, tmp_path):
    monkeypatch.setattr(wake_module, "sd", types.SimpleNamespace(InputStream=object))
    model_cls = make_ow_model_class(models={"jarvis": 1, "computer": 2, "hey_jarvis": 3})
    install_fake_openwakeword(monkeypatch, tmp_path, model_cls, with_models=True)
    plugin = WakeWordPlugin()

    asyncio.run(
        plugin.setup(
            make_context({"wake_words": ["jarvis", "missing_word"], "wake_sensitivity": 0.5})
        )
    )

    assert plugin.error is None
    assert isinstance(plugin.model, model_cls)
    assert plugin.model.inference_framework == "onnx"
    assert plugin.available_models == ["jarvis", "computer", "hey_jarvis"]
    # Only requested words that exist locally are kept.
    assert plugin.wake_words == ["jarvis"]
    assert plugin.sensitivity == 0.5


def test_setup_without_models_and_without_auto_download_reports_unavailable(monkeypatch, tmp_path):
    monkeypatch.setattr(wake_module, "sd", types.SimpleNamespace(InputStream=object))
    model_cls = make_ow_model_class()
    install_fake_openwakeword(monkeypatch, tmp_path, model_cls, with_models=False)
    plugin = WakeWordPlugin()

    asyncio.run(plugin.setup(make_context({"wake_word_auto_download": False})))

    assert plugin.error is not None
    assert "not downloaded" in plugin.error
    assert "wake_word_auto_download=true" in plugin.error
    assert plugin.model is None
    assert model_cls.instances == []


def test_setup_without_models_auto_download_invokes_download_then_loads(monkeypatch, tmp_path):
    monkeypatch.setattr(wake_module, "sd", types.SimpleNamespace(InputStream=object))
    model_cls = make_ow_model_class()
    resources = tmp_path / "openwakeword" / "resources" / "models"
    calls: list[str] = []

    def fake_download() -> None:
        calls.append("downloaded")
        resources.mkdir(parents=True, exist_ok=True)
        (resources / "jarvis.onnx").touch()

    install_fake_openwakeword(monkeypatch, tmp_path, model_cls, with_models=False, download=fake_download)
    plugin = WakeWordPlugin()

    asyncio.run(plugin.setup(make_context({"wake_word_auto_download": True})))

    assert calls == ["downloaded"]
    assert plugin.error is None
    assert plugin.model is not None
    assert plugin.available_models == ["jarvis", "computer"]


def test_setup_model_construction_failure_records_error(monkeypatch, tmp_path):
    monkeypatch.setattr(wake_module, "sd", types.SimpleNamespace(InputStream=object))
    model_cls = make_ow_model_class(fail_with="onnx runtime missing")
    install_fake_openwakeword(monkeypatch, tmp_path, model_cls, with_models=True)
    plugin = WakeWordPlugin()

    asyncio.run(plugin.setup(make_context()))

    assert plugin.error == "OpenWakeWord unavailable: onnx runtime missing"
    assert plugin.model is None


# ── start/stop/status tools ───────────────────────────────────────────────

def test_status_and_stop_before_start(monkeypatch):
    plugin, _fake_sd = plugin_with_fake_model(monkeypatch, FakeModel())
    plugin.error = "some earlier error"

    status = asyncio.run(plugin._tool_status())
    stopped = asyncio.run(plugin._tool_stop())

    assert status == {
        "listening": False,
        "available": True,
        "wake_words": ["jarvis"],
        "available_models": [],
        "sensitivity": 0.8,
        "error": "some earlier error",
    }
    assert stopped == {"status": "stopped"}


def test_start_without_model_raises_and_tool_reports_unavailable(monkeypatch):
    monkeypatch.setattr(wake_module, "sd", make_fake_sd())
    plugin = WakeWordPlugin()
    plugin.error = "OpenWakeWord unavailable: nope"

    async def scenario():
        with pytest.raises(RuntimeError, match="OpenWakeWord unavailable: nope"):
            await plugin.start(lambda name: None)
        return await plugin._tool_start(wake_words=["jarvis"], sensitivity=0.7)

    result = asyncio.run(scenario())

    assert result["status"] == "unavailable"
    assert result["error"] == "OpenWakeWord unavailable: nope"
    assert result["wake_words"] == ["jarvis"]
    assert result["available_models"] == []
    assert plugin.sensitivity == 0.7


def test_tool_start_status_stop_lifecycle_with_fake_model(monkeypatch):
    model = FakeModel(default={"computer": 0.0})
    plugin, fake_sd = plugin_with_fake_model(monkeypatch, model)
    captured: dict = {}

    async def scenario():
        try:
            captured["status_before"] = await plugin._tool_status()
            captured["start_result"] = await plugin._tool_start(
                wake_words=["computer"], sensitivity=0.6
            )
            captured["thread"] = plugin._thread
            captured["status_listening"] = await plugin._tool_status()
            captured["predicted"] = await wait_until(lambda: model.predict_calls >= 2)
        finally:
            captured["stop_result"] = await plugin._tool_stop()
        captured["status_after"] = await plugin._tool_status()

    asyncio.run(scenario())

    assert captured["predicted"] is True
    assert captured["start_result"] == {"status": "listening", "wake_words": ["computer"]}
    assert captured["status_before"]["listening"] is False
    assert captured["status_before"]["available"] is True
    assert captured["status_listening"]["listening"] is True
    assert captured["status_listening"]["sensitivity"] == 0.6
    assert captured["stop_result"] == {"status": "stopped"}
    assert captured["status_after"]["listening"] is False
    assert captured["thread"] is not None
    assert not captured["thread"].is_alive()
    assert plugin._thread is None
    assert fake_sd.streams and fake_sd.streams[0].reads > 0
    assert fake_sd.streams[0].kwargs["samplerate"] == plugin.sample_rate
    assert fake_sd.streams[0].kwargs["channels"] == 1
    assert fake_sd.streams[0].kwargs["dtype"] == "float32"
    assert fake_sd.streams[0].kwargs["blocksize"] == plugin.chunk_size


def test_second_start_while_listening_reuses_thread(monkeypatch):
    model = FakeModel()
    plugin, fake_sd = plugin_with_fake_model(monkeypatch, model)
    captured: dict = {}

    async def scenario():
        try:
            await plugin.start(lambda name: None)
            captured["thread"] = plugin._thread
            await plugin.start(lambda name: None)
            captured["thread_after_second_start"] = plugin._thread
            captured["predicted"] = await wait_until(lambda: model.predict_calls >= 1)
        finally:
            await plugin.stop()

    asyncio.run(scenario())

    assert captured["predicted"] is True
    assert captured["thread_after_second_start"] is captured["thread"]
    assert len(fake_sd.streams) == 1


# ── listen loop ───────────────────────────────────────────────────────────

def test_listen_loop_async_callback_only_above_threshold_for_wake_word(monkeypatch):
    model = FakeModel(
        script=[
            {"jarvis": 0.8},       # exactly at threshold: strict > means no fire
            {"computer": 0.99},    # not a configured wake word: no fire
            {"jarvis": 0.79},      # below threshold: no fire
            {"jarvis": 0.95},      # fires
        ],
        default={"jarvis": 0.0},
    )
    plugin, _fake_sd = plugin_with_fake_model(monkeypatch, model, sensitivity=0.8)
    detected: list[str] = []

    async def on_wake(name):
        detected.append(name)

    async def scenario():
        try:
            await plugin.start(on_wake)
            return await wait_until(lambda: bool(detected) and model.predict_calls >= 5)
        finally:
            await plugin.stop()

    assert asyncio.run(scenario()) is True
    assert detected == ["jarvis"]
    # Samples handed to the model are int16 mono at chunk size.
    assert model.seen_samples
    assert all(dtype == np.int16 for dtype, _shape in model.seen_samples)
    assert all(shape == (plugin.chunk_size,) for _dtype, shape in model.seen_samples)


def test_listen_loop_sync_callback_invoked_for_every_detection_in_chunk(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG, logger=WAKE_LOGGER)
    model = FakeModel(
        script=[{"jarvis": 0.99, "computer": 0.99}],
        default={"jarvis": 0.0, "computer": 0.0},
    )
    plugin, _fake_sd = plugin_with_fake_model(
        monkeypatch, model, wake_words=("jarvis", "computer")
    )
    detected: list[str] = []

    def sync_on_wake(name):  # plain sync callback, as _tool_start passes
        detected.append(name)

    async def scenario():
        try:
            await plugin.start(sync_on_wake)
            return await wait_until(lambda: model.predict_calls >= 3)
        finally:
            await plugin.stop()

    assert asyncio.run(scenario()) is True
    assert detected == ["jarvis", "computer"]
    assert "A coroutine object is required" not in caplog.text
    assert "Wake word predict error" not in caplog.text


def test_listen_loop_sync_callback_failure_does_not_abort_chunk(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG, logger=WAKE_LOGGER)
    model = FakeModel(
        script=[{"jarvis": 0.99, "computer": 0.99}],
        default={"jarvis": 0.0, "computer": 0.0},
    )
    plugin, _fake_sd = plugin_with_fake_model(
        monkeypatch, model, wake_words=("jarvis", "computer")
    )
    attempted: list[str] = []

    def failing_on_wake(name):
        attempted.append(name)
        if name == "jarvis":
            raise RuntimeError("callback boom")

    async def scenario():
        try:
            await plugin.start(failing_on_wake)
            return await wait_until(lambda: model.predict_calls >= 3)
        finally:
            await plugin.stop()

    assert asyncio.run(scenario()) is True
    assert attempted == ["jarvis", "computer"]
    assert "Wake word predict error" not in caplog.text


def test_tool_start_detection_does_not_log_predict_error(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG, logger=WAKE_LOGGER)
    model = FakeModel(script=[{"jarvis": 0.99}], default={"jarvis": 0.0})
    plugin, _fake_sd = plugin_with_fake_model(monkeypatch, model)
    captured: dict = {}

    async def scenario():
        try:
            captured["start_result"] = await plugin._tool_start()
            captured["predicted"] = await wait_until(lambda: model.predict_calls >= 2)
        finally:
            captured["stop_result"] = await plugin._tool_stop()

    asyncio.run(scenario())

    assert captured["predicted"] is True
    assert captured["start_result"]["status"] == "listening"
    assert captured["stop_result"] == {"status": "stopped"}
    assert "A coroutine object is required" not in caplog.text
    assert "Wake word predict error" not in caplog.text


def test_listen_loop_input_stream_failure_clears_listening(monkeypatch, caplog):
    class BadStream:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            raise RuntimeError("no microphone")

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(wake_module, "sd", types.SimpleNamespace(InputStream=BadStream))
    plugin = WakeWordPlugin()
    plugin.model = FakeModel()
    plugin.error = None

    async def scenario():
        try:
            await plugin.start(lambda name: None)
            return await wait_until(lambda: not plugin._listening)
        finally:
            await plugin.stop()

    assert asyncio.run(scenario()) is True
    assert plugin._listening is False
    assert "listen loop failed" in caplog.text
    assert "no microphone" in caplog.text


def test_listen_loop_without_sounddevice_clears_listening(monkeypatch, caplog):
    monkeypatch.setattr(wake_module, "sd", None)
    plugin = WakeWordPlugin()
    plugin.model = FakeModel()  # start() only checks the model; the loop re-checks sd
    plugin.error = None

    async def scenario():
        try:
            await plugin.start(lambda name: None)
            return await wait_until(lambda: not plugin._listening)
        finally:
            await plugin.stop()

    assert asyncio.run(scenario()) is True
    assert plugin._listening is False
    assert "sounddevice is not installed" in caplog.text


def test_stop_with_blocked_read_keeps_thread_ref_and_old_thread_exits_after_restart(monkeypatch):
    fake_sd = make_fake_sd(block_first_stream=True)
    monkeypatch.setattr(wake_module, "sd", fake_sd)
    plugin = WakeWordPlugin()
    plugin.model = FakeModel()
    plugin.error = None
    captured: dict = {}

    async def on_wake(name):
        captured.setdefault("detections", []).append(name)

    async def scenario():
        try:
            await plugin.start(on_wake)
            captured["thread"] = plugin._thread
            captured["entered"] = await wait_until(lambda: fake_sd.entered.is_set(), timeout=2)
            # stop() joins for up to 2s; the fake read is still blocked, so
            # the thread is alive afterwards and its reference must be kept
            # (otherwise the thread is orphaned and a restart would leave
            # two loops running off the shared _listening flag).
            await plugin.stop()
            captured["alive_after_stop"] = captured["thread"].is_alive()
            captured["thread_ref_after_stop"] = plugin._thread
            await plugin.start(on_wake)
            captured["second_thread"] = plugin._thread
            fake_sd.release.set()
            captured["old_exited"] = await wait_until(
                lambda: not captured["thread"].is_alive(), timeout=2
            )
            captured["second_alive_while_old_exited"] = captured["second_thread"].is_alive()
        finally:
            fake_sd.release.set()
            await plugin.stop()

    asyncio.run(scenario())

    assert captured["entered"] is True
    assert captured["alive_after_stop"] is True
    assert captured["thread_ref_after_stop"] is captured["thread"]
    assert captured["second_thread"] is not captured["thread"]
    assert captured["old_exited"] is True
    assert captured["second_alive_while_old_exited"] is True
    assert not captured["second_thread"].is_alive()

"""Unit tests for IndicConformer STT plugin, Whisper eviction, and STT language routing."""

from __future__ import annotations

import asyncio
import base64
import io
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

sf = pytest.importorskip("soundfile")

from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.registry import PluginRegistry
from jarvis_one.platform.stt_router import select_stt_route, transcribe_routed
from jarvis_one.plugins.stt_indic.plugin import (
    IndicConformerSTTPlugin,
    _split_audio_chunks,
    decode_ctc_greedy,
    extract_log_mel_features,
    normalize_indic_language,
)
from jarvis_one.plugins.stt_whisper.plugin import WhisperSTTPlugin

REPO_ROOT = Path(__file__).resolve().parents[2]
INDIC_DIR = REPO_ROOT / "models" / "audio" / "indic_conformer"
INDIC_PRESENT = (INDIC_DIR / "encoder.onnx").is_file() and (INDIC_DIR / "ctc_decoder.onnx").is_file()
ORT_AVAILABLE = importlib.util.find_spec("onnxruntime") is not None


def _wav_b64(samples: np.ndarray, sample_rate: int = 16000) -> str:
    buf = io.BytesIO()
    sf.write(buf, samples, sample_rate, format="WAV", subtype="PCM_16")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def test_stt_indic_discovered_and_missing_dir_honest(tmp_path):
    reg = PluginRegistry(PluginContext(settings={}, events=EventBus()))
    discovered = reg.discover()
    assert "stt_indic" in discovered
    declared = {spec.name for spec in reg.plugins["stt_indic"].tools()}
    assert declared == {"stt_indic.transcribe", "stt_indic.status"}

    plugin = IndicConformerSTTPlugin(model_dir=tmp_path / "absent")
    status = asyncio.run(plugin._tool_status())
    assert status["available"] is False
    assert "model directory not found" in status["reason"]


def test_indic_language_normalization_and_chunking():
    assert normalize_indic_language("Hindi") == "hi"
    assert normalize_indic_language("bn-IN") == "bn"
    assert normalize_indic_language("Bangla") == "bn"
    assert normalize_indic_language("en-US") is None

    # 25 s audio with clear quiet valley at ~12.5 s -> split into <=15 s chunks near quiet point
    rng = np.random.default_rng(7)
    audio = rng.normal(0.0, 0.2, size=16000 * 25).astype(np.float32)
    audio[int(16000 * 12.4) : int(16000 * 12.7)] = 0.0
    chunks = _split_audio_chunks(audio, sample_rate=16000, max_chunk_seconds=15.0, min_chunk_seconds=10.0)
    assert len(chunks) == 2
    assert all(c.size <= 16000 * 15 for c in chunks)
    assert 12.3 <= chunks[0].size / 16000.0 <= 12.8


def test_extract_log_mel_features_and_greedy_ctc():
    mel_filters = np.ones((257, 80), dtype=np.float32) * 0.01
    feat, length = extract_log_mel_features(np.zeros(16000, dtype=np.float32), mel_filters)
    assert feat.shape[0] == 1 and feat.shape[1] == 80
    assert feat.shape[2] == int(length[0]) and int(length[0]) > 90

    lang_entry = {"ids": [0, 1, 2, 10], "tokens": ["<unk>", "\u2581नम", "स्ते", "|"]}
    logprobs = np.full((1, 5, 12), -20.0, dtype=np.float32)
    logprobs[0, 0, 1] = 5.0
    logprobs[0, 1, 1] = 5.0
    logprobs[0, 2, 10] = 5.0  # blank
    logprobs[0, 3, 2] = 5.0
    logprobs[0, 4, 10] = 5.0
    assert decode_ctc_greedy(logprobs, 5, lang_entry) == "नमस्ते"


def test_stt_language_routing_matrix_and_dispatch():
    assert select_stt_route(language="en-US").plugin == "stt_sherpa"
    assert select_stt_route(language="bn").plugin == "stt_indic"
    assert select_stt_route(command="please listen in Bengali").plugin == "stt_indic"
    assert select_stt_route(command="please listen in Bengali").language == "bn"
    assert select_stt_route(settings={"voice": {"stt_language": "hi"}}).plugin == "stt_indic"
    assert select_stt_route(language="fr").plugin == "stt_whisper"
    assert select_stt_route().plugin == "stt_whisper"

    calls: list[tuple[str, dict]] = []

    async def _fake_resolver(tool_name: str):
        async def _handler(**kwargs):
            calls.append((tool_name, dict(kwargs)))
            return {"available": True, "text": f"ok:{tool_name}:{kwargs.get('language')}"}

        return SimpleNamespace(handler=_handler)

    res_bn = asyncio.run(
        transcribe_routed(
            None,
            tool_resolver=_fake_resolver,
            audio_b64="AA==",
            command="switch to bengali",
        )
    )
    assert res_bn["routed_provider"] == "stt_indic"
    assert calls[-1][0] == "stt_indic.transcribe"
    assert calls[-1][1]["language"] == "bn"

    res_en = asyncio.run(
        transcribe_routed(
            None,
            tool_resolver=_fake_resolver,
            audio_b64="AA==",
            language="en",
        )
    )
    assert res_en["routed_provider"] == "stt_sherpa"
    assert calls[-1][0] == "stt_sherpa.transcribe"


def test_whisper_unload_and_external_pool_registration(monkeypatch):
    from jarvis_one.platform import chat_backends

    registered: list[object] = []
    released: list[bool] = []
    monkeypatch.setattr(chat_backends, "register_external_model", lambda holder: registered.append(holder))
    monkeypatch.setattr(chat_backends, "release_loaded_ggufs", lambda: (released.append(True) or 0))

    plugin = WhisperSTTPlugin()
    fake_whisper_mod = SimpleNamespace(WhisperModel=lambda *a, **kw: SimpleNamespace(transcribe=lambda *x, **y: ([], None)))
    monkeypatch.setitem(__import__("sys").modules, "faster_whisper", fake_whisper_mod)

    assert plugin._ensure_model() is True
    assert registered == [plugin]
    assert released == [True]
    assert plugin.unload() is True
    assert plugin.model is None
    assert plugin.unload() is False


@pytest.mark.skipif(
    not INDIC_PRESENT
    or not ORT_AVAILABLE,
    reason="IndicConformer ONNX weights or runtime not present",
)
def test_real_indic_conformer_silence_and_unload():
    plugin = IndicConformerSTTPlugin()
    silence_b64 = _wav_b64(np.zeros(16000, dtype=np.float32), 16000)
    res = asyncio.run(plugin._tool_transcribe(silence_b64, language="hi", format="wav"))
    assert res["available"] is True
    assert res["language"] == "hi"
    assert res["text"] == ""
    assert plugin.unload() is True
    assert plugin.status()["loaded"] is False

"""Tests for the sherpa-onnx STT plugin.

Covers tool registration, honest WAV vs raw-float32 decoding, honest
unavailable reporting, and — when the real Parakeet model downloaded under
``models/audio/sherpa/`` is present — real inference on synthesized speech
audio plus the model's bundled test wav. Speech proof audio is generated
with the Windows SAPI TTS voice where available (see the module-level
helper); tests skip (not fake-pass) when no speech fixture and no model
test wav are available.
"""

from __future__ import annotations

import asyncio
import base64
import io
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.registry import PluginRegistry
from jarvis_one.plugins.stt_sherpa.plugin import SherpaSTTPlugin, _decode_audio_b64

KNOWN_PHRASE = "the quick brown fox jumps over the lazy dog"
REPO_ROOT = Path(__file__).resolve().parents[2]
# Resolved through the plugin's own priority logic (Moonshine int8), not a
# hardcoded repo: the Parakeet-TDT v2/v3 int8 exports abort natively in
# sherpa-onnx 2.0.4 and are quarantined as DISABLED-* dirs on disk.
_DEFAULT_PLUGIN = SherpaSTTPlugin()
MODEL_DIR = _DEFAULT_PLUGIN.model_dir
MODEL_PRESENT = MODEL_DIR.is_dir() and any(
    (MODEL_DIR / name).is_file()
    for name in ("encoder.int8.onnx", "encode.int8.onnx")
) and (MODEL_DIR / "tokens.txt").is_file()


def make_context() -> PluginContext:
    return PluginContext(settings={"voice": {}}, events=EventBus())


def _wav_b64(samples: np.ndarray, sample_rate: int = 22050) -> str:
    """Encode samples as a real WAV (non-16k rate exercises resampling)."""
    import soundfile as sf

    buf = io.BytesIO()
    sf.write(buf, np.asarray(samples, dtype=np.float32), sample_rate, format="WAV")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _synthesize_speech_wav(text: str, out_path: Path) -> bool:
    """Synthesize real speech with Windows SAPI (System.Speech) to a WAV."""
    if sys.platform != "win32":
        return False
    ps = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$s.SetOutputToWaveFile({str(out_path)!r}); "
        f"$s.Speak({text!r}); $s.Dispose()"
    )
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", ps],
            capture_output=True, text=True, timeout=120,
        )
    except Exception:
        return False
    return proc.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 1000


def test_tools_are_declared_and_plugin_discovered():
    reg = PluginRegistry(make_context())
    discovered = reg.discover()
    assert "stt_sherpa" in discovered
    declared = {spec.name for spec in reg.plugins["stt_sherpa"].tools()}
    assert declared == {"stt_sherpa.transcribe", "stt_sherpa.status"}


def test_status_is_honest_without_loading_model():
    pytest.importorskip("sherpa_onnx")
    plugin = SherpaSTTPlugin(model_dir=MODEL_DIR)
    status = asyncio.run(plugin._tool_status())
    assert status["sherpa_onnx_version"]  # installed in the venv
    assert status["loaded"] is False  # lazy: status must not load it
    assert status["model_dir"] == str(MODEL_DIR)


def test_status_reports_missing_model_honestly(tmp_path):
    pytest.importorskip("sherpa_onnx")
    plugin = SherpaSTTPlugin(model_dir=tmp_path / "does-not-exist")
    status = asyncio.run(plugin._tool_status())
    assert status["available"] is False
    assert "model directory not found" in status["reason"]
    assert status["model_type"] is None


def test_wav_decoding_downmixes_and_resamples():
    pytest.importorskip("soundfile")
    rng = np.random.default_rng(0)
    stereo = rng.normal(size=(22050, 2)).astype(np.float32) * 0.1  # 1s @22050, stereo
    decoded = _decode_audio_b64(_wav_b64(stereo, 22050), "auto", 16000)
    assert decoded["detected_format"] == "wav"
    assert decoded["input_sample_rate"] == 22050
    assert decoded["input_channels"] == 2
    assert decoded["samples"].dtype == np.float32
    assert abs(decoded["samples"].size - 16000) <= 2  # resampled to 16 kHz


def test_raw_float32_decoding_and_invalid_inputs_are_honest():
    raw = base64.b64encode(np.zeros(16000, dtype="<f4").tobytes()).decode("ascii")
    decoded = _decode_audio_b64(raw, "float32", 16000)
    assert decoded["detected_format"] == "float32"
    assert decoded["samples"].size == 16000

    with pytest.raises(ValueError):
        _decode_audio_b64("!!!not-base64!!!", "auto", 16000)
    with pytest.raises(ValueError):
        _decode_audio_b64(base64.b64encode(b"abc").decode("ascii"), "float32", 16000)  # 3 bytes
    with pytest.raises(ValueError):
        _decode_audio_b64(base64.b64encode(b"RIFFxxxxWAVEgarbage").decode("ascii"), "wav", 16000)

    plugin = SherpaSTTPlugin(model_dir=tmp_path_missing())
    result = asyncio.run(plugin._tool_transcribe("!!!not-base64!!!"))
    assert result["success"] is False
    assert result["text"] == ""
    assert "not valid base64" in result["reason"]


def tmp_path_missing() -> Path:
    return REPO_ROOT / "models" / "audio" / "sherpa" / "__missing_model_dir__"


@pytest.mark.skipif(not MODEL_PRESENT, reason="no real sherpa model downloaded yet")
def test_real_model_transcribes_silence_as_empty():
    plugin = SherpaSTTPlugin()
    silence_b64 = _wav_b64(np.zeros(16000, dtype=np.float32), 16000)
    result = asyncio.run(plugin._tool_transcribe(silence_b64, format="wav"))
    assert result["available"] is True
    assert result["text"] == ""
    assert result["model_type"] in ("transducer", "moonshine")


@pytest.mark.skipif(not MODEL_PRESENT, reason="no real sherpa model downloaded yet")
def test_real_model_transcribes_model_bundled_speech():
    candidates = sorted((MODEL_DIR / "test_wavs").glob("*.wav")) if (MODEL_DIR / "test_wavs").is_dir() else []
    if not candidates:
        pytest.skip("no bundled test wav was downloaded with the model")
    test_wav = candidates[0]
    plugin = SherpaSTTPlugin()
    result = asyncio.run(plugin._tool_transcribe(base64.b64encode(test_wav.read_bytes()).decode("ascii"), format="wav"))
    assert result["available"] is True
    assert result["text"].strip() != ""  # real speech must not come back empty


@pytest.mark.skipif(not MODEL_PRESENT, reason="no real sherpa model downloaded yet")
def test_real_model_transcribes_synthesized_speech(tmp_path):
    wav_path = tmp_path / "sapi_phrase.wav"
    if not _synthesize_speech_wav(KNOWN_PHRASE, wav_path):
        pytest.skip("Windows SAPI TTS unavailable on this machine")
    plugin = SherpaSTTPlugin()
    result = asyncio.run(
        plugin._tool_transcribe(base64.b64encode(wav_path.read_bytes()).decode("ascii"), format="wav")
    )
    assert result["available"] is True
    transcript = result["text"].lower()
    # Word-level overlap with the known phrase (TTS/ASR punctuation and
    # minor errors allowed, but this must recognize most of the sentence).
    expected = set(KNOWN_PHRASE.split())
    heard = set(transcript.replace(".", " ").replace(",", " ").split())
    assert len(expected & heard) >= 6, f"expected phrase {KNOWN_PHRASE!r}, got {result['text']!r}"

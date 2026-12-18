"""
STT Sherpa Plugin — sherpa-onnx speech-to-text.

Real offline inference via ``sherpa-onnx`` (``OfflineRecognizer``), alongside
the faster-whisper plugin. Models live under ``models/audio/sherpa/`` and
are auto-detected in priority order: Parakeet-v3-patched (int8, proven),
Parakeet-v3-float (fp32, proven), Moonshine base int8, Moonshine tiny int8
(see "Model directory resolution" below).

Parakeet-TDT note (proven with sherpa-onnx 2.0.4): the v3 exports
(``csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3`` fp32 and ``...-v3-int8``)
abort natively when loaded through the *generic* transducer path —
``InitDecoder: 'vocab_size' does not exist in the metadata`` followed by a
process abort (exit -1). Neither the fp32 nor the int8 decoder carries
``vocab_size`` (fp32 decoder metadata is empty; int8 only ``onnx.infer``).
Patching the int8 decoder's metadata with ``vocab_size=8193`` alone only
moves the abort to the next missing key (``context_size``), and adding that
too lets the generic path load but decoding then fails (the NeMo encoder
expects 128-dim features and the NeMo decoder takes LSTM state inputs the
generic decoder never supplies). The working path is sherpa-onnx's NeMo
transducer implementation (``model_type="nemo_transducer"``), which reads
``vocab_size``/``pred_rnn_layers``/``feat_dim`` from the *encoder* metadata
(``vocab_size=8192`` + blank = 8193 tokens, TDT detected from the encoder
``url``) and needs no decoder metadata. Both fp32 and int8 v3 transcribe
the SAPI proof phrase exactly through that path. The kept on-disk model is
``parakeet-v3-patched`` (int8 package whose decoder additionally carries
the ``vocab_size=8193`` patch — harmless under the NeMo path, documented in
that directory's README); a downloaded ``parakeet-v3-float`` fp32 package is
likewise auto-detected and routed through the NeMo path.

Model directory resolution (first hit wins):

1. ``JARVIS_SHERPA_MODEL_DIR`` environment variable
2. ``stt_sherpa.model_dir`` / ``stt_sherpa.sherpa_model_dir`` setting
3. ``voice.sherpa_model_dir`` setting
4. first complete candidate under ``<repo>/models/audio/sherpa/`` in the
   priority order Parakeet-v3-patched (int8, proven), Parakeet-v3-float
   (fp32, proven), Moonshine-base-int8, Moonshine-tiny-int8
5. first complete model directory found under ``<repo>/models/audio/sherpa/``
   (directories starting with ``DISABLED`` are skipped)

The recognizer loads lazily on first transcription. ``stt_sherpa.status``
reports (without loading the model) whether sherpa-onnx is importable and
which model files are present/missing, so an absent model or a missing
dependency is an honest ``available=False`` plus a concrete ``reason`` —
never fabricated text.

Audio input to ``stt_sherpa.transcribe`` is base64. Two honest encodings
are supported, selected by the ``format`` parameter:

- ``"wav"`` (default in ``auto`` when the bytes start with ``RIFF``/``WAVE``):
  a real WAV file, decoded with ``soundfile`` (any sample rate / channel
  count; downmixed to mono and resampled to 16 kHz).
- ``"float32"``: raw little-endian float32 PCM at ``sample_rate`` Hz
  (default 16000), the same convention as the whisper plugin. This is
  *not* auto-detected from WAV bytes — pass ``format="float32"`` explicitly,
  or leave ``format="auto"``/``"wav"`` for WAV input.

``format="auto"`` treats RIFF/WAVE bytes as WAV and anything else as raw
float32. A decode failure is reported in the result instead of being
silently reinterpreted.
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import os
import time
from pathlib import Path
from typing import Any, AsyncIterator, Optional

import numpy as np

from jarvis_one.platform.voice import AudioChunk, TranscriptionResult, SAMPLE_RATE
from jarvis_one.platform.voice_providers import STTProvider
from jarvis_one.platform.plugin import PluginContext, ToolSpec

logger = logging.getLogger("jarvis_one.plugins.stt_sherpa")

# Priority order for auto-detection. Moonshine-base (English, ~273 MB) loads
# first for low RAM and crisp local dictation (while stt_whisper handles
# multilingual). Parakeet-TDT v3 remains supported via the NeMo transducer path
# if Moonshine is absent or selected via JARVIS_SHERPA_MODEL_DIR.
_DEFAULT_MODEL_CANDIDATES = (
    "sherpa-onnx-moonshine-base-en-int8",
    "sherpa-onnx-moonshine-tiny-en-int8",
    "parakeet-v3-float",
)
_DEFAULT_MODEL_SUBDIR = _DEFAULT_MODEL_CANDIDATES[0]
# Candidate encoder/decoder/joiner filenames, int8 preferred (smaller).
_TRANSDUCER_FILES = {
    "encoder": ("encoder.int8.onnx", "encoder.onnx"),
    "decoder": ("decoder.int8.onnx", "decoder.onnx"),
    "joiner": ("joiner.int8.onnx", "joiner.onnx"),
}
_MOONSHINE_FILES = {
    "preprocessor": ("preprocess.onnx",),
    "encoder": ("encode.int8.onnx", "encode.onnx"),
    "uncached_decoder": ("uncached_decode.int8.onnx", "uncached_decode.onnx"),
    "cached_decoder": ("cached_decode.int8.onnx", "cached_decode.onnx"),
}


def _repo_root() -> Path:
    # src/jarvis_one/plugins/stt_sherpa/plugin.py -> repo root is parents[4]
    # (stt_sherpa, plugins, jarvis_one, src, <root>).
    here = Path(__file__).resolve()
    for candidate in here.parents:
        if (candidate / "models" / "audio").is_dir() or (candidate / "pyproject.toml").is_file():
            return candidate
    return here.parents[4] if len(here.parents) > 4 else Path.cwd()


def _first_existing(directory: Path, names: tuple[str, ...]) -> Optional[Path]:
    for name in names:
        path = directory / name
        if path.is_file():
            return path
    return None


def _detect_model(directory: Path) -> dict[str, Any]:
    """Inspect a model directory without loading anything."""
    info: dict[str, Any] = {
        "model_dir": str(directory),
        "exists": directory.is_dir(),
        "model_type": None,
        "files": {},
        "missing": [],
    }
    if not info["exists"]:
        info["missing"] = ["<model directory>"]
        return info

    tokens = directory / "tokens.txt"
    info["files"]["tokens.txt"] = {"exists": tokens.is_file(), "size": tokens.stat().st_size if tokens.is_file() else 0}
    if not tokens.is_file():
        info["missing"].append("tokens.txt")

    transducer = {k: _first_existing(directory, v) for k, v in _TRANSDUCER_FILES.items()}
    moonshine = {k: _first_existing(directory, v) for k, v in _MOONSHINE_FILES.items()}
    for group, prefix in ((transducer, ""), (moonshine, "moonshine:")):
        for key, path in group.items():
            chosen = path.name if path else (prefix + _TRANSDUCER_FILES.get(key, _MOONSHINE_FILES.get(key, ()))[0] if key in _TRANSDUCER_FILES else prefix + _MOONSHINE_FILES[key][0])
            info["files"][chosen if path else key] = {
                "exists": path is not None,
                "size": path.stat().st_size if path else 0,
            }

    if all(transducer.values()) and tokens.is_file():
        info["model_type"] = "transducer"
        info["paths"] = {k: str(v) for k, v in transducer.items()}
        info["paths"]["tokens"] = str(tokens)
    elif all(moonshine.values()) and tokens.is_file():
        info["model_type"] = "moonshine"
        info["paths"] = {k: str(v) for k, v in moonshine.items()}
        info["paths"]["tokens"] = str(tokens)
    else:
        missing = [k for k, v in transducer.items() if v is None] or [k for k, v in moonshine.items() if v is None]
        info["missing"] = sorted(set(info["missing"] + missing))
    return info


def _is_nemo_transducer_model(model_dir: Path, encoder_path: str) -> bool:
    """True if a transducer model must load via sherpa's NeMo path.

    Parakeet-TDT (fp32 and int8) carries its ``vocab_size`` etc. in the
    *encoder* metadata (``model_type=EncDecRNNTBPEModel``, a ``parakeet-tdt``
    url) and its decoder takes LSTM-state inputs; the generic transducer
    path aborts on its missing decoder metadata. The directory-name check
    runs first so the common case never pays for an ONNX metadata read.
    """
    if "parakeet" in model_dir.name.lower():
        return True
    try:
        import onnx

        model = onnx.load(str(encoder_path), load_external_data=False)
        meta = {kv.key: kv.value for kv in model.metadata_props}
    except Exception:  # noqa: BLE001 - metadata is a routing hint only
        return False
    if str(meta.get("model_type", "")).startswith("EncDecRNNT"):
        return True
    return "parakeet-tdt" in str(meta.get("url", "")).lower()


def _resample_to_16k(samples: np.ndarray, sample_rate: int) -> np.ndarray:
    if sample_rate == SAMPLE_RATE or samples.size == 0:
        return np.ascontiguousarray(samples, dtype=np.float32)
    duration = samples.size / float(sample_rate)
    n_out = max(1, int(round(duration * SAMPLE_RATE)))
    x_old = np.linspace(0.0, duration, num=samples.size, endpoint=False)
    x_new = np.linspace(0.0, duration, num=n_out, endpoint=False)
    return np.interp(x_new, x_old, samples).astype(np.float32)


def _decode_audio_b64(audio_b64: str, fmt: str = "auto", sample_rate: int = SAMPLE_RATE) -> dict[str, Any]:
    """Decode base64 audio honestly: WAV via soundfile, or raw float32 PCM.

    Returns dict with ``samples`` (mono float32 @16k), ``detected_format``,
    ``input_sample_rate`` and ``input_channels``. Raises ``ValueError`` with
    a concrete message on any undecodable input.
    """
    if not audio_b64 or not str(audio_b64).strip():
        raise ValueError("audio_b64 is empty")
    fmt = (fmt or "auto").lower()
    if fmt not in {"auto", "wav", "float32"}:
        raise ValueError(f"unsupported audio format {fmt!r}; expected 'auto', 'wav' or 'float32'")
    try:
        raw = base64.b64decode(str(audio_b64).strip(), validate=True)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"audio_b64 is not valid base64: {exc}") from exc
    if not raw:
        raise ValueError("audio_b64 decoded to zero bytes")

    is_wav = len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WAVE"
    if fmt == "wav" or (fmt == "auto" and is_wav):
        try:
            import soundfile as sf
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"soundfile is required to decode WAV audio but is unavailable: {exc}") from exc
        try:
            samples, sr = sf.read(io.BytesIO(raw), dtype="float32", always_2d=True)
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"failed to decode WAV audio with soundfile: {exc}") from exc
        channels = int(samples.shape[1]) if samples.ndim == 2 else 1
        mono = samples.mean(axis=1) if channels > 1 else samples[:, 0]
        return {
            "samples": _resample_to_16k(np.asarray(mono, dtype=np.float32), int(sr)),
            "detected_format": "wav",
            "input_sample_rate": int(sr),
            "input_channels": channels,
        }

    if fmt == "wav":  # unreachable; handled above
        raise ValueError("unreachable")
    # Raw float32 PCM (explicit, or auto with non-WAV bytes).
    if len(raw) % 4 != 0:
        raise ValueError(
            f"raw float32 audio has {len(raw)} bytes, not a multiple of 4; "
            "pass WAV bytes with format='wav'/'auto' or complete float32 PCM"
        )
    samples = np.frombuffer(raw, dtype="<f4").astype(np.float32)
    return {
        "samples": _resample_to_16k(samples, int(sample_rate)),
        "detected_format": "float32",
        "input_sample_rate": int(sample_rate),
        "input_channels": 1,
    }


class SherpaSTTPlugin(STTProvider):
    name = "stt_sherpa"
    version = "1.0.0"

    def __init__(self, model_dir: Optional[str | Path] = None) -> None:
        self.model = None  # sherpa_onnx.OfflineRecognizer, lazily loaded
        self.model_dir: Path = Path(model_dir) if model_dir else self._default_model_dir()
        self.model_type: Optional[str] = None
        self.num_threads: int = 4
        self._load_error: Optional[str] = None
        self._listening = False
        self._on_final: Optional[Any] = None
        self._ctx: Optional[PluginContext] = None

    # ── configuration / discovery ─────────────────────────────────────

    @staticmethod
    def _default_model_dir() -> Path:
        base = _repo_root() / "models" / "audio" / "sherpa"
        for candidate in _DEFAULT_MODEL_CANDIDATES:
            path = base / candidate
            if path.is_dir() and _detect_model(path)["model_type"]:
                return path
        return base / _DEFAULT_MODEL_SUBDIR

    def _resolve_model_dir(self, cfg: dict[str, Any]) -> Path:
        env = os.environ.get("JARVIS_SHERPA_MODEL_DIR", "").strip()
        if env:
            return Path(env)
        for key in ("model_dir", "sherpa_model_dir"):
            if cfg.get(key):
                return Path(str(cfg[key]))
        default = self._default_model_dir()
        if default.is_dir():
            return default
        # Fall back to any complete model dir under models/audio/sherpa/
        # (skipping DISABLED* quarantine dirs, e.g. crashing Parakeet exports).
        base = _repo_root() / "models" / "audio" / "sherpa"
        if base.is_dir():
            for child in sorted(p for p in base.iterdir() if p.is_dir()):
                if child.name.startswith("DISABLED"):
                    continue
                if _detect_model(child)["model_type"]:
                    return child
        return default

    async def setup(self, context: PluginContext) -> None:
        self._ctx = context
        settings = context.settings or {}
        cfg = dict(settings.get("voice") or {})
        cfg.update(dict(settings.get("stt_sherpa") or {}))
        if not os.environ.get("JARVIS_SHERPA_MODEL_DIR") and not cfg.get("model_dir") and not cfg.get("sherpa_model_dir"):
            # Explicit constructor arg (tests) wins over re-resolution.
            if self.model_dir == self._default_model_dir():
                self.model_dir = self._resolve_model_dir(cfg)
        else:
            self.model_dir = self._resolve_model_dir(cfg)
        try:
            self.num_threads = int(cfg.get("num_threads") or 4)
        except (TypeError, ValueError):
            self.num_threads = 4
        logger.info("Sherpa STT ready (lazy): model_dir=%s threads=%s", self.model_dir, self.num_threads)

    def unload(self) -> bool:
        """Release the loaded sherpa-onnx recognizer to free RAM."""
        import gc

        had = self.model is not None
        old = self.model
        self.model = None
        self.model_type = None
        del old
        if had:
            gc.collect()
            logger.info("Unloaded Sherpa STT recognizer to free RAM")
        return had

    async def teardown(self) -> None:
        self.unload()
        self._listening = False
        self._on_final = None

    # ── status ─────────────────────────────────────────────────────────

    def _sherpa_version(self) -> Optional[str]:
        try:
            import sherpa_onnx

            return str(getattr(sherpa_onnx, "__version__", "unknown"))
        except Exception:  # noqa: BLE001
            return None

    def status(self) -> dict[str, Any]:
        """Honest availability report; does not load the model."""
        info = _detect_model(self.model_dir)
        version = self._sherpa_version()
        loaded = self.model is not None
        if version is None:
            reason = "sherpa_onnx is not installed in this interpreter (pip install sherpa-onnx)"
        elif not info["exists"]:
            reason = f"model directory not found: {self.model_dir}"
        elif info["model_type"] is None:
            reason = f"no complete sherpa-onnx model in {self.model_dir}; missing: {', '.join(info['missing'])}"
        elif self._load_error:
            reason = self._load_error
        else:
            reason = None
        return {
            "available": bool(version and info["model_type"] and not self._load_error),
            "reason": reason,
            "loaded": loaded,
            "sherpa_onnx_version": version,
            "model_dir": info["model_dir"],
            "model_type": info["model_type"] or self.model_type,
            "files": info["files"],
            "missing": info["missing"],
            "expected_sample_rate": SAMPLE_RATE,
            "num_threads": self.num_threads,
        }

    # ── lazy model load ────────────────────────────────────────────────

    def _ensure_model(self) -> bool:
        if self.model is not None:
            return True
        info = _detect_model(self.model_dir)
        if info["model_type"] is None:
            self._load_error = self.status()["reason"] or f"incomplete sherpa-onnx model in {self.model_dir}"
            logger.warning("Sherpa STT unavailable: %s", self._load_error)
            return False
        try:
            import sherpa_onnx
        except Exception as exc:  # noqa: BLE001
            self._load_error = f"sherpa_onnx is not installed in this interpreter (pip install sherpa-onnx): {exc}"
            logger.warning("Sherpa STT unavailable: %s", self._load_error)
            return False
        paths = info["paths"]
        try:
            if info["model_type"] == "transducer":
                kwargs: dict[str, Any] = dict(
                    encoder=paths["encoder"],
                    decoder=paths["decoder"],
                    joiner=paths["joiner"],
                    tokens=paths["tokens"],
                    num_threads=self.num_threads,
                    decoding_method="greedy_search",
                    provider="cpu",
                )
                if _is_nemo_transducer_model(self.model_dir, paths["encoder"]):
                    # Parakeet-TDT: NeMo path reads vocab_size/feat_dim from
                    # the encoder metadata; the generic path aborts on the
                    # decoder's missing metadata (see module docstring).
                    kwargs["model_type"] = "nemo_transducer"
                else:
                    bpe_vocab = self.model_dir / "bpe.vocab"
                    if bpe_vocab.is_file():
                        kwargs["modeling_unit"] = "bpe"
                        kwargs["bpe_vocab"] = str(bpe_vocab)
                try:
                    recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(**kwargs)
                except TypeError:
                    kwargs.pop("modeling_unit", None)
                    kwargs.pop("bpe_vocab", None)
                    recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(**kwargs)
            else:  # moonshine
                recognizer = sherpa_onnx.OfflineRecognizer.from_moonshine(
                    preprocessor=paths["preprocessor"],
                    encoder=paths["encoder"],
                    uncached_decoder=paths["uncached_decoder"],
                    cached_decoder=paths["cached_decoder"],
                    tokens=paths["tokens"],
                    num_threads=self.num_threads,
                    decoding_method="greedy_search",
                    provider="cpu",
                )
        except Exception as exc:  # noqa: BLE001
            self._load_error = f"failed to load sherpa-onnx {info['model_type']} model from {self.model_dir}: {exc}"
            logger.warning("Sherpa STT unavailable: %s", self._load_error)
            self.model = None
            return False
        self.model = recognizer
        self.model_type = info["model_type"]
        self._load_error = None
        try:
            from jarvis_one.platform.chat_backends import register_external_model

            register_external_model(self)
        except Exception:  # noqa: BLE001
            pass
        logger.info("Sherpa STT loaded: type=%s model_dir=%s", self.model_type, self.model_dir)
        return True

    # ── core decode ────────────────────────────────────────────────────

    def _transcribe_samples(self, samples: np.ndarray, sample_rate: int = SAMPLE_RATE) -> str:
        if not self._ensure_model():
            return ""
        mono = np.asarray(samples, dtype=np.float32)
        if mono.ndim > 1:
            mono = mono.mean(axis=1)
        mono = _resample_to_16k(np.ascontiguousarray(mono), int(sample_rate))
        if mono.size == 0:
            return ""
        stream = self.model.create_stream()
        stream.accept_waveform(SAMPLE_RATE, mono)
        self.model.decode_stream(stream)
        result = stream.result
        text = getattr(result, "text", "") or ""
        return str(text).strip()

    # ── STTProvider interface ──────────────────────────────────────────

    async def transcribe(self, audio: AudioChunk, language: Optional[str] = None) -> TranscriptionResult:
        start = time.time()
        # language is accepted for STTProvider compatibility; the offline
        # sherpa models used here take no language argument (Parakeet v2 and
        # Moonshine-en are English models), so it is not faked.
        text = await asyncio.to_thread(
            self._transcribe_samples,
            np.asarray(audio.samples, dtype=np.float32),
            int(getattr(audio, "sample_rate", SAMPLE_RATE) or SAMPLE_RATE),
        )
        return TranscriptionResult(
            text=text,
            confidence=0.0,  # sherpa-onnx offline API exposes no calibrated confidence here
            language=None,
            duration_seconds=time.time() - start,
            is_final=True,
        )

    async def transcribe_stream(
        self, chunks: AsyncIterator[AudioChunk]
    ) -> AsyncIterator[TranscriptionResult]:
        buffer: list[np.ndarray] = []
        sample_rate = SAMPLE_RATE
        async for chunk in chunks:
            samples = np.asarray(chunk.samples, dtype=np.float32)
            if samples.ndim > 1:
                samples = samples.mean(axis=1)
            buffer.append(samples)
            sample_rate = int(getattr(chunk, "sample_rate", SAMPLE_RATE) or SAMPLE_RATE)
        if buffer:
            audio = AudioChunk(samples=np.concatenate(buffer), sample_rate=sample_rate)
            yield await self.transcribe(audio)

    async def start_listening(self, on_final: callable) -> None:
        self._listening = True
        self._on_final = on_final
        logger.info("Sherpa STT continuous listening started (flag only; no mic capture in this plugin)")

    async def stop_listening(self) -> None:
        self._listening = False
        self._on_final = None
        logger.info("Sherpa STT continuous listening stopped")

    # ── tools ──────────────────────────────────────────────────────────

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name="stt_sherpa.transcribe",
                description=(
                    "Transcribe audio with sherpa-onnx (Parakeet-TDT or Moonshine). "
                    "audio_b64 is base64: a WAV file (format='wav'/'auto') decoded "
                    "with soundfile, or raw little-endian float32 PCM "
                    "(format='float32', at sample_rate Hz). Audio is downmixed to "
                    "mono and resampled to 16kHz. The language parameter is accepted "
                    "for compatibility but ignored by these English models."
                ),
                handler=self._tool_transcribe,
                parameters={
                    "type": "object",
                    "properties": {
                        "audio_b64": {
                            "type": "string",
                            "description": "Base64-encoded WAV audio, or raw float32 PCM when format='float32'",
                        },
                        "format": {
                            "type": "string",
                            "enum": ["auto", "wav", "float32"],
                            "description": "'auto' (default): RIFF/WAVE bytes -> WAV, else float32 PCM. 'wav': decode as WAV via soundfile. 'float32': raw float32 PCM.",
                            "default": "auto",
                        },
                        "sample_rate": {
                            "type": "integer",
                            "description": "Sample rate of raw float32 audio (default 16000); ignored for WAV (read from file)",
                            "default": 16000,
                        },
                        "language": {
                            "type": "string",
                            "description": "Optional language code (accepted for compatibility; ignored by the English Parakeet/Moonshine models)",
                        },
                    },
                    "required": ["audio_b64"],
                },
                safety="safe",
                category="voice",
            ),
            ToolSpec(
                name="stt_sherpa.status",
                description="Report sherpa-onnx availability, model files, and lazy-load state without loading the model.",
                handler=self._tool_status,
                parameters={"type": "object", "properties": {}, "required": []},
                safety="safe",
                category="voice",
            ),
        ]

    async def _tool_transcribe(
        self,
        audio_b64: str,
        format: str = "auto",
        sample_rate: int = SAMPLE_RATE,
        language: Optional[str] = None,
    ) -> dict:
        start = time.time()
        decoded: Optional[dict[str, Any]] = None
        try:
            decoded = await asyncio.to_thread(_decode_audio_b64, audio_b64, format, int(sample_rate or SAMPLE_RATE))
            samples = decoded["samples"]
            if samples.size == 0:
                raise ValueError("audio decoded to zero samples")
            text = await asyncio.to_thread(self._transcribe_samples, samples, SAMPLE_RATE)
        except ValueError as exc:
            is_decode_error = decoded is None
            return {
                "success": False,
                "available": False if is_decode_error else (self.model is not None),
                "reason": str(exc),
                "error": str(exc),
                "text": "",
                "confidence": 0.0,
                "language": None,
                "duration_seconds": time.time() - start,
                "model_type": self.model_type,
                "model_dir": str(self.model_dir),
                "input_format": decoded["detected_format"] if decoded else None,
                "input_sample_rate": decoded["input_sample_rate"] if decoded else None,
                "input_channels": decoded["input_channels"] if decoded else None,
            }
        loaded = self.model is not None
        return {
            "success": loaded,
            "available": loaded,
            "reason": None if loaded else self._load_error,
            "error": None if loaded else self._load_error,
            "text": text,
            "confidence": 0.0,
            "language": None,
            "duration_seconds": time.time() - start,
            "model_type": self.model_type,
            "model_dir": str(self.model_dir),
            "input_format": decoded["detected_format"],
            "input_sample_rate": decoded["input_sample_rate"],
            "input_channels": decoded["input_channels"],
            "num_samples": int(samples.size),
        }

    async def _tool_status(self) -> dict:
        return self.status()


# Export the plugin class for discovery
Plugin = SherpaSTTPlugin

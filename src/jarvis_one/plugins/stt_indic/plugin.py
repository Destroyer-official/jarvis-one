"""
STT Indic Plugin — AI4Bharat IndicConformer-600M multilingual CTC (plain ONNX Runtime).

Runs the 8-bit dynamically quantized CTC ONNX export
(``manasdutta04/indic-conformer-600m-multilingual-onnx``, MIT license) directly
via ``onnxruntime`` + pure NumPy preprocessing without PyTorch or
``trust_remote_code``. Supports the 22 scheduled Indian languages configured in
``languages.json`` (`hi`, `bn`, `as`, `brx`, `doi`, `gu`, `kn`, `kok`, `ks`,
`mai`, `ml`, `mni`, `mr`, `ne`, `or`, `pa`, `sa`, `sat`, `sd`, `ta`, `te`,
`ur`).

Because IndicConformer CTC has no built-in language identification, callers pass
an explicit language code/name (`hi`, `bn`, ...) or fall back to
``stt_indic.default_language`` / ``voice.indic_language``. Long clips are split
at quiet pauses into chunks up to ~15 s (``max_chunk_seconds=15.0``), and the
model integrates with the shared JARVIS eviction pool via
``register_external_model`` + ``release_loaded_ggufs`` + ``unload()``.
"""

from __future__ import annotations

import asyncio
import base64
import gc
import io
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, AsyncIterator, Optional

import numpy as np

from jarvis_one.platform.plugin import PluginContext, ToolSpec
from jarvis_one.platform.voice import AudioChunk, SAMPLE_RATE, TranscriptionResult
from jarvis_one.platform.voice_providers import STTProvider

logger = logging.getLogger("jarvis_one.plugins.stt_indic")

DEFAULT_MODEL_SUBDIR = Path("models") / "audio" / "indic_conformer"
REQUIRED_FILES = (
    "encoder.onnx",
    "ctc_decoder.onnx",
    "languages.json",
    "mel_filters.f32",
)
INDIC_LANGUAGES: tuple[str, ...] = (
    "as", "bn", "brx", "doi", "gu", "hi", "kn", "kok", "ks", "mai", "ml",
    "mni", "mr", "ne", "or", "pa", "sa", "sat", "sd", "ta", "te", "ur",
)
INDIC_LANGUAGE_ALIASES: dict[str, str] = {
    "assamese": "as",
    "bengali": "bn",
    "bangla": "bn",
    "bodo": "brx",
    "dogri": "doi",
    "gujarati": "gu",
    "hindi": "hi",
    "kannada": "kn",
    "konkani": "kok",
    "kashmiri": "ks",
    "maithili": "mai",
    "malayalam": "ml",
    "manipuri": "mni",
    "meitei": "mni",
    "marathi": "mr",
    "nepali": "ne",
    "odia": "or",
    "oriya": "or",
    "punjabi": "pa",
    "panjabi": "pa",
    "sanskrit": "sa",
    "santali": "sat",
    "sindhi": "sd",
    "tamil": "ta",
    "telugu": "te",
    "urdu": "ur",
}

_HANN_400_IN_512 = np.zeros(512, dtype=np.float32)
_HANN_400_IN_512[56:456] = np.hanning(400).astype(np.float32)


def _repo_root() -> Path:
    here = Path(__file__).resolve()
    for candidate in here.parents:
        if (candidate / "models" / "audio").is_dir() or (candidate / "pyproject.toml").is_file():
            return candidate
    return here.parents[4] if len(here.parents) > 4 else Path.cwd()


def normalize_indic_language(value: Optional[str]) -> Optional[str]:
    """Normalize an explicit Indic language code or name to its 2/3-letter key."""
    if not value:
        return None
    cleaned = str(value).strip().lower().replace("_", "-")
    if not cleaned:
        return None
    if cleaned in INDIC_LANGUAGE_ALIASES:
        return INDIC_LANGUAGE_ALIASES[cleaned]
    primary = cleaned.split("-", 1)[0]
    if primary in INDIC_LANGUAGES:
        return primary
    if primary in INDIC_LANGUAGE_ALIASES:
        return INDIC_LANGUAGE_ALIASES[primary]
    return None


def _resample_to_16k(samples: np.ndarray, sample_rate: int) -> np.ndarray:
    if sample_rate == SAMPLE_RATE or samples.size == 0:
        return np.ascontiguousarray(samples, dtype=np.float32)
    duration = samples.size / float(sample_rate)
    n_out = max(1, int(round(duration * SAMPLE_RATE)))
    x_old = np.linspace(0.0, duration, num=samples.size, endpoint=False)
    x_new = np.linspace(0.0, duration, num=n_out, endpoint=False)
    return np.interp(x_new, x_old, samples).astype(np.float32)


def _decode_audio_b64(audio_b64: str, fmt: str = "auto", sample_rate: int = SAMPLE_RATE) -> dict[str, Any]:
    """Decode base64 audio (WAV via soundfile or raw float32 PCM) to 16 kHz mono float32."""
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
        import soundfile as sf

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


def _split_audio_chunks(
    samples: np.ndarray,
    sample_rate: int = SAMPLE_RATE,
    max_chunk_seconds: float = 15.0,
    min_chunk_seconds: float = 10.0,
) -> list[np.ndarray]:
    """Split audio longer than ``max_chunk_seconds`` at quiet pause boundaries."""
    mono = np.ascontiguousarray(samples, dtype=np.float32)
    if mono.size == 0:
        return []
    max_samples = max(1, int(round(max_chunk_seconds * sample_rate)))
    if mono.size <= max_samples or max_chunk_seconds <= 0:
        return [mono]

    min_samples = min(max_samples - 1, max(1, int(round(min_chunk_seconds * sample_rate))))
    hop = max(1, int(round(0.02 * sample_rate)))  # 20 ms RMS window
    chunks: list[np.ndarray] = []
    start = 0
    total = mono.size
    while start < total:
        end_limit = min(total, start + max_samples)
        if end_limit >= total:
            chunks.append(mono[start:total])
            break
        search_lo = start + min_samples
        if search_lo >= end_limit - hop:
            cut = end_limit
        else:
            window_slice = mono[search_lo:end_limit]
            n_win = max(1, window_slice.size // hop)
            trimmed = window_slice[: n_win * hop].reshape(n_win, hop)
            rms = np.sqrt(np.mean(trimmed * trimmed, axis=1))
            best_win = int(np.argmin(rms))
            cut = search_lo + best_win * hop + (hop // 2)
        cut = max(start + 1, min(cut, total))
        chunks.append(mono[start:cut])
        start = cut
    return chunks


def extract_log_mel_features(samples: np.ndarray, mel_filters: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Compute IndicConformer NeMo-compatible [1, 80, T] normalized log-mel features."""
    x = np.asarray(samples, dtype=np.float32)
    if x.size == 0:
        return np.zeros((1, 80, 0), dtype=np.float32), np.array([0], dtype=np.int64)
    pre = np.empty_like(x)
    pre[0] = x[0]
    if x.size > 1:
        pre[1:] = x[1:] - 0.97 * x[:-1]
    pad = min(256, max(0, pre.size - 1))
    padded = np.pad(pre, (pad, pad), mode="reflect") if pad > 0 else pre
    if padded.size < 512:
        padded = np.pad(padded, (0, 512 - padded.size))
    n_frames = 1 + (padded.size - 512) // 160
    strides = (padded.strides[0] * 160, padded.strides[0])
    frames = np.lib.stride_tricks.as_strided(padded, shape=(n_frames, 512), strides=strides)
    spec = np.fft.rfft(frames * _HANN_400_IN_512, n=512, axis=1)
    power = (spec.real * spec.real + spec.imag * spec.imag).astype(np.float32)
    mel = np.matmul(power, mel_filters)
    log_mel = np.log(mel + np.float32(2.0 ** -24)).T  # (80, T)
    mean = log_mel.mean(axis=1, keepdims=True)
    ddof = 1 if log_mel.shape[1] > 1 else 0
    std = log_mel.std(axis=1, ddof=ddof, keepdims=True)
    norm = (log_mel - mean) / (std + np.float32(1e-5))
    return norm[None, :, :].astype(np.float32), np.array([norm.shape[1]], dtype=np.int64)


def decode_ctc_greedy(
    logprobs: np.ndarray,
    encoded_length: int,
    lang_entry: dict[str, Any],
) -> str:
    """Greedy language-masked CTC decode using ``languages.json`` indices/pieces."""
    if encoded_length <= 0 or logprobs.ndim != 3:
        return ""
    ids = lang_entry["ids"]
    tokens = lang_entry["tokens"]
    blank_idx = len(ids) - 1
    frames = min(int(encoded_length), int(logprobs.shape[1]))
    sub = np.take(logprobs[0, :frames, :], ids, axis=1)
    best = np.argmax(sub, axis=-1)
    pieces: list[str] = []
    prev: Optional[int] = None
    for raw_idx in best:
        idx = int(raw_idx)
        if idx != prev and idx != blank_idx and 0 <= idx < len(tokens):
            tok = tokens[idx]
            if tok != "<unk>":
                pieces.append(tok)
        prev = idx
    return "".join(pieces).replace("\u2581", " ").strip()


def _detect_model_dir(directory: Path) -> dict[str, Any]:
    files: dict[str, Any] = {}
    missing: list[str] = []
    exists = directory.is_dir()
    if not exists:
        return {
            "model_dir": str(directory),
            "exists": False,
            "complete": False,
            "files": {},
            "missing": ["<model directory>"],
        }
    for name in REQUIRED_FILES:
        path = directory / name
        ok = path.is_file() and path.stat().st_size > 0
        files[name] = {"exists": ok, "size": path.stat().st_size if ok else 0}
        if not ok:
            missing.append(name)
    return {
        "model_dir": str(directory),
        "exists": True,
        "complete": not missing,
        "files": files,
        "missing": missing,
    }


class IndicConformerSTTPlugin(STTProvider):
    """Plain-ONNX IndicConformer speech-to-text plugin for 22 Indian languages."""

    name = "stt_indic"
    version = "1.0.0"

    def __init__(
        self,
        model_dir: Optional[str | Path] = None,
        *,
        session_factory: Optional[Any] = None,
    ) -> None:
        self.model_dir: Path = Path(model_dir) if model_dir else (_repo_root() / DEFAULT_MODEL_SUBDIR)
        self.default_language: str = "hi"
        self.chunk_seconds: float = 15.0
        self.num_threads: int = 4
        self._session_factory = session_factory
        self._encoder: Any = None
        self._decoder: Any = None
        self._mel_filters: Optional[np.ndarray] = None
        self._languages: Optional[dict[str, Any]] = None
        self._load_error: Optional[str] = None
        self._load_lock = threading.Lock()
        self._listening = False
        self._on_final: Optional[Any] = None
        self._ctx: Optional[PluginContext] = None

    async def setup(self, context: PluginContext) -> None:
        self._ctx = context
        settings = context.settings or {}
        voice_cfg = dict(settings.get("voice") or {})
        cfg = dict(settings.get("stt_indic") or {})
        env_dir = os.environ.get("JARVIS_INDIC_STT_DIR", "").strip()
        if env_dir:
            self.model_dir = Path(env_dir)
        elif cfg.get("model_dir"):
            self.model_dir = Path(str(cfg["model_dir"]))

        raw_lang = (
            os.environ.get("JARVIS_INDIC_LANGUAGE")
            or cfg.get("default_language")
            or voice_cfg.get("indic_language")
            or self.default_language
        )
        normalized = normalize_indic_language(str(raw_lang))
        if normalized:
            self.default_language = normalized

        try:
            self.chunk_seconds = float(cfg.get("chunk_seconds") or 15.0)
        except (TypeError, ValueError):
            self.chunk_seconds = 15.0
        try:
            self.num_threads = int(cfg.get("num_threads") or 4)
        except (TypeError, ValueError):
            self.num_threads = 4
        logger.info(
            "IndicConformer STT ready (lazy): model_dir=%s default_lang=%s chunk_s=%.1f",
            self.model_dir,
            self.default_language,
            self.chunk_seconds,
        )

    def unload(self) -> bool:
        """Release ONNX Runtime sessions and lookup tables from RAM."""
        with self._load_lock:
            had = any(
                x is not None
                for x in (self._encoder, self._decoder, self._mel_filters, self._languages)
            )
            self._encoder = None
            self._decoder = None
            self._mel_filters = None
            self._languages = None
        if had:
            gc.collect()
            logger.info("Unloaded IndicConformer STT sessions to free RAM")
        return had

    async def teardown(self) -> None:
        self.unload()
        self._listening = False
        self._on_final = None
        self._load_error = None

    def _ort_version(self) -> Optional[str]:
        if self._session_factory is not None:
            return "injected"
        try:
            import onnxruntime as ort

            return str(getattr(ort, "__version__", "unknown"))
        except Exception:  # noqa: BLE001
            return None

    def status(self) -> dict[str, Any]:
        """Honest availability report; never loads ONNX sessions."""
        info = _detect_model_dir(self.model_dir)
        ort_ver = self._ort_version()
        loaded = self._encoder is not None and self._decoder is not None
        if not info["exists"]:
            reason = f"model directory not found: {self.model_dir}"
        elif not info["complete"]:
            reason = f"incomplete IndicConformer directory {self.model_dir}; missing: {', '.join(info['missing'])}"
        elif ort_ver is None:
            reason = "onnxruntime is not installed in this interpreter (pip install onnxruntime)"
        elif self._load_error:
            reason = self._load_error
        else:
            reason = None
        return {
            "available": bool(ort_ver and info["complete"] and not self._load_error),
            "reason": reason,
            "loaded": loaded,
            "onnxruntime_version": ort_ver,
            "model_dir": info["model_dir"],
            "files": info["files"],
            "missing": info["missing"],
            "default_language": self.default_language,
            "supported_languages": list(INDIC_LANGUAGES),
            "chunk_seconds": self.chunk_seconds,
            "expected_sample_rate": SAMPLE_RATE,
        }

    def _ensure_model(self) -> bool:
        if (
            self._encoder is not None
            and self._decoder is not None
            and self._mel_filters is not None
            and self._languages is not None
        ):
            return True
        with self._load_lock:
            if (
                self._encoder is not None
                and self._decoder is not None
                and self._mel_filters is not None
                and self._languages is not None
            ):
                return True
            info = _detect_model_dir(self.model_dir)
            if not info["complete"]:
                self._load_error = self.status()["reason"] or f"incomplete IndicConformer model in {self.model_dir}"
                logger.warning("IndicConformer STT unavailable: %s", self._load_error)
                return False
            try:
                if self._session_factory is None:
                    try:
                        from jarvis_one.platform.chat_backends import (
                            register_external_model,
                            release_loaded_ggufs,
                        )

                        register_external_model(self)
                        release_loaded_ggufs()
                    except Exception:  # noqa: BLE001
                        pass
                    import onnxruntime as ort

                    opts = ort.SessionOptions()
                    if self.num_threads > 0:
                        opts.intra_op_num_threads = self.num_threads
                    enc = ort.InferenceSession(
                        str(self.model_dir / "encoder.onnx"),
                        sess_options=opts,
                        providers=["CPUExecutionProvider"],
                    )
                    dec = ort.InferenceSession(
                        str(self.model_dir / "ctc_decoder.onnx"),
                        sess_options=opts,
                        providers=["CPUExecutionProvider"],
                    )
                else:
                    enc = self._session_factory(str(self.model_dir / "encoder.onnx"))
                    dec = self._session_factory(str(self.model_dir / "ctc_decoder.onnx"))

                fb = np.fromfile(str(self.model_dir / "mel_filters.f32"), dtype="<f4").reshape(257, 80)
                with (self.model_dir / "languages.json").open("r", encoding="utf-8") as handle:
                    langs = json.load(handle)
            except Exception as exc:  # noqa: BLE001
                self._load_error = f"failed to load IndicConformer ONNX model from {self.model_dir}: {exc}"
                logger.warning("IndicConformer STT unavailable: %s", self._load_error)
                self._encoder = None
                self._decoder = None
                return False

            self._encoder = enc
            self._decoder = dec
            self._mel_filters = fb
            self._languages = langs
            self._load_error = None
            logger.info("IndicConformer STT loaded from %s", self.model_dir)
            return True

    def _transcribe_samples(
        self,
        samples: np.ndarray,
        sample_rate: int = SAMPLE_RATE,
        language: Optional[str] = None,
    ) -> tuple[str, str]:
        requested = normalize_indic_language(language) if language else self.default_language
        if not requested:
            raise ValueError(
                f"unsupported Indic language {language!r}; supported: {', '.join(INDIC_LANGUAGES)}"
            )
        if not self._ensure_model():
            return "", requested
        lang_entry = (self._languages or {}).get(requested)
        if not isinstance(lang_entry, dict):
            raise ValueError(f"language {requested!r} missing from languages.json")

        mono = np.asarray(samples, dtype=np.float32)
        if mono.ndim > 1:
            mono = mono.mean(axis=1)
        mono = _resample_to_16k(np.ascontiguousarray(mono), int(sample_rate))
        chunks = _split_audio_chunks(mono, SAMPLE_RATE, max_chunk_seconds=self.chunk_seconds)
        if not chunks:
            return "", requested

        parts: list[str] = []
        for chunk in chunks:
            feat, flen = extract_log_mel_features(chunk, self._mel_filters)
            if flen[0] <= 0:
                continue
            enc_out, enc_len = self._encoder.run(
                ["outputs", "encoded_lengths"],
                {"audio_signal": feat, "length": flen},
            )
            logprobs = self._decoder.run(
                ["logprobs"],
                {"encoder_output": enc_out},
            )[0]
            piece = decode_ctc_greedy(logprobs, int(enc_len[0]), lang_entry)
            if piece:
                parts.append(piece)
        return " ".join(parts).strip(), requested

    # ── STTProvider interface ──────────────────────────────────────────

    async def transcribe(self, audio: AudioChunk, language: Optional[str] = None) -> TranscriptionResult:
        start = time.time()
        raw_lang = language or self.default_language
        try:
            text, lang = await asyncio.to_thread(
                self._transcribe_samples,
                np.asarray(audio.samples, dtype=np.float32),
                int(getattr(audio, "sample_rate", SAMPLE_RATE) or SAMPLE_RATE),
                raw_lang,
            )
        except ValueError as exc:
            self._load_error = str(exc)
            return TranscriptionResult(
                text="",
                confidence=0.0,
                language=None,
                duration_seconds=time.time() - start,
                is_final=True,
            )
        return TranscriptionResult(
            text=text,
            confidence=0.0,  # CTC greedy logprobs do not produce calibrated probability
            language=lang,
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

    async def start_listening(self, on_final: Any) -> None:
        self._listening = True
        self._on_final = on_final
        logger.info("IndicConformer STT continuous listening started (flag only)")

    async def stop_listening(self) -> None:
        self._listening = False
        self._on_final = None
        logger.info("IndicConformer STT continuous listening stopped")

    # ── tools ──────────────────────────────────────────────────────────

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name="stt_indic.transcribe",
                description=(
                    "Transcribe Indic speech (22 Indian languages including hi, bn, ta, te, kn, mr, gu, pa) "
                    "offline using IndicConformer-600M CTC ONNX (no auto language detect: pass language e.g. 'hi' or 'bn')."
                ),
                handler=self._tool_transcribe,
                parameters={
                    "type": "object",
                    "properties": {
                        "audio_b64": {
                            "type": "string",
                            "description": "Base64-encoded WAV audio, or raw float32 PCM when format='float32'",
                        },
                        "language": {
                            "type": "string",
                            "description": "Explicit Indic language code/name (e.g. 'hi', 'bn', 'hindi', 'bengali')",
                        },
                        "format": {
                            "type": "string",
                            "enum": ["auto", "wav", "float32"],
                            "default": "auto",
                        },
                        "sample_rate": {
                            "type": "integer",
                            "default": 16000,
                        },
                    },
                    "required": ["audio_b64"],
                },
                safety="safe",
                category="voice",
            ),
            ToolSpec(
                name="stt_indic.status",
                description="Report IndicConformer ONNX availability, files, supported languages, and lazy-load state.",
                handler=self._tool_status,
                parameters={"type": "object", "properties": {}, "required": []},
                safety="safe",
                category="voice",
            ),
        ]

    async def _tool_transcribe(
        self,
        audio_b64: str,
        language: Optional[str] = None,
        format: str = "auto",
        sample_rate: int = SAMPLE_RATE,
    ) -> dict[str, Any]:
        start = time.time()
        decoded: Optional[dict[str, Any]] = None
        try:
            decoded = await asyncio.to_thread(_decode_audio_b64, audio_b64, format, int(sample_rate or SAMPLE_RATE))
            samples = decoded["samples"]
            if samples.size == 0:
                raise ValueError("audio decoded to zero samples")
            text, used_lang = await asyncio.to_thread(
                self._transcribe_samples, samples, SAMPLE_RATE, language
            )
        except ValueError as exc:
            is_decode_error = decoded is None
            return {
                "success": False,
                "available": False if is_decode_error else (self._encoder is not None),
                "reason": str(exc),
                "error": str(exc),
                "text": "",
                "confidence": 0.0,
                "language": normalize_indic_language(language),
                "duration_seconds": time.time() - start,
                "model_dir": str(self.model_dir),
                "input_format": decoded["detected_format"] if decoded else None,
                "input_sample_rate": decoded["input_sample_rate"] if decoded else None,
                "input_channels": decoded["input_channels"] if decoded else None,
            }
        loaded = self._encoder is not None and self._decoder is not None
        return {
            "success": loaded,
            "available": loaded,
            "reason": None if loaded else self._load_error,
            "error": None if loaded else self._load_error,
            "text": text,
            "confidence": 0.0,
            "language": used_lang,
            "duration_seconds": time.time() - start,
            "model_dir": str(self.model_dir),
            "input_format": decoded["detected_format"],
            "input_sample_rate": decoded["input_sample_rate"],
            "input_channels": decoded["input_channels"],
            "num_samples": int(samples.size),
        }

    async def _tool_status(self) -> dict[str, Any]:
        return self.status()


Plugin = IndicConformerSTTPlugin

"""
TTS Qwen3 Plugin — Qwen3-TTS GGUF served by llama.cpp ``llama-server``.

Real synthesis path (no fake audio, ever):

1. A Windows llama.cpp prebuilt ``llama-server.exe`` (Vulkan preferred,
   CPU fallback) from the official ``ggml-org/llama.cpp`` GitHub releases.
2. Qwen3-TTS GGUF weights plus the ``mmproj`` projector (speech-tokenizer
   encoder + code2wav codec decoder) it needs, downloaded to
   ``models/audio/qwen3-tts/``.
3. ``POST /v1/audio/speech`` (OpenAI-compatible, documented in the
   llama.cpp server README) returning a real WAV.

Model-file note (verified 2026-12-15 via the Hugging Face API):
``ggml-org/Qwen3-TTS-12Hz-1.7B-Base-GGUF`` is the only Qwen3-TTS GGUF
repository published by ggml-org (the llama.cpp maintainers) — there is
no official 0.6B GGUF there, and ``Qwen/Qwen3-TTS-12Hz-0.6B-Base`` ships
safetensors only. Community 0.6B GGUFs (e.g. khimaros) target the
separate qwen3-tts.cpp fork format (split talker/tokenizer files, no
llama.cpp mmproj), so the smallest llama.cpp-compatible official GGUF
is the 1.7B Base Q4_K_M talker + Q8_0 mmproj used here. Any other
talker/mmproj GGUF pair dropped into ``models/audio/qwen3-tts/`` is
auto-detected the same way.

Lifecycle: the plugin is lazy. ``setup()`` and ``tts_qwen3.status``
never start anything. The llama-server subprocess is spawned on the
chosen port only on the first ``tts_qwen3.synthesize`` call (or an
explicit ``start_server()``), waited on via ``GET /health``, reused for
later calls, and stopped by ``teardown()``. If the executable, talker
GGUF, or mmproj is missing — or the server exits / errors — the tool
returns ``success=False`` with a concrete ``reason`` and empty audio.
It never fabricates a waveform.

Resolution order:
- server exe: ``JARVIS_LLAMA_SERVER_EXE`` env, ``tts_qwen3.llama_server_exe``
  setting, else first hit under ``D:\\llama-server`` (vulkan\\, then cpu\\,
  then a recursive search) or next to the repo.
- model dir: ``JARVIS_QWEN3_TTS_MODEL_DIR`` env, ``tts_qwen3.model_dir``
  setting, else ``<repo>/models/audio/qwen3-tts/``.
- port: ``tts_qwen3.port`` setting, ``JARVIS_QWEN3_TTS_PORT`` env,
  default 18081.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import logging
import os
import subprocess  # noqa: S404 - this plugin's job is running llama-server
import tempfile
import time
import wave
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import numpy as np

from jarvis_one.platform.plugin import PluginContext, ToolSpec
from jarvis_one.platform.voice import SAMPLE_RATE, SynthesisResult
from jarvis_one.platform.voice_providers import TTSProvider

logger = logging.getLogger("jarvis_one.plugins.tts_qwen3")

_DEFAULT_PORT = 18081
_DEFAULT_LANG = "en"
# llama-server executable search roots, in priority order (Vulkan first:
# the AMD Vega iGPU here serves the 1.7B talker far faster than CPU, and
# the CPU build is kept as an automatic fallback).
_LLAMA_SERVER_ROOTS = (Path(r"D:\llama-server"),)
_MODEL_SUBDIR = Path("models") / "audio" / "qwen3-tts"


def _repo_root() -> Path:
    # src/jarvis_one/plugins/tts_qwen3/plugin.py -> repo root is parents[4]
    # (tts_qwen3, plugins, jarvis_one, src, <root>).
    here = Path(__file__).resolve()
    for candidate in here.parents:
        if (candidate / "models" / "audio").is_dir() or (candidate / "pyproject.toml").is_file():
            return candidate
    return here.parents[4] if len(here.parents) > 4 else Path.cwd()


def _find_server_exe(explicit: str | Path | None = None) -> Path | None:
    if explicit:
        path = Path(str(explicit))
        return path if path.is_file() else None
    env = os.environ.get("JARVIS_LLAMA_SERVER_EXE", "").strip()
    if env:
        path = Path(env)
        return path if path.is_file() else None
    exe_name = "llama-server.exe" if os.name == "nt" else "llama-server"
    for root in _LLAMA_SERVER_ROOTS:
        for sub in ("vulkan", "cpu", ""):
            path = root / sub / exe_name
            if path.is_file():
                return path
    # Last resort: recursive search of the known root (any layout), then
    # a repo-local vendor dir if a future install uses one.
    for root in _LLAMA_SERVER_ROOTS:
        if root.is_dir():
            hits = sorted(root.rglob(exe_name))
            if hits:
                # Prefer a path mentioning vulkan, else first hit.
                for hit in hits:
                    if "vulkan" in str(hit).lower():
                        return hit
                return hits[0]
    local = _repo_root() / "vendor" / "llama.cpp" / exe_name
    return local if local.is_file() else None


def _detect_models(model_dir: Path) -> dict[str, Any]:
    """Inspect the model directory without loading anything."""
    info: dict[str, Any] = {
        "model_dir": str(model_dir),
        "exists": model_dir.is_dir(),
        "talker_gguf": None,
        "talker_size": 0,
        "mmproj_gguf": None,
        "mmproj_size": 0,
        "files": [],
        "missing": [],
    }
    if not info["exists"]:
        info["missing"] = [
            "<model directory>",
            "talker GGUF (*.gguf, non-mmproj)",
            "mmproj GGUF (mmproj-*.gguf projector/codec)",
        ]
        return info

    ggufs = sorted(p for p in model_dir.glob("*.gguf") if p.is_file())
    info["files"] = [
        {"name": p.name, "size": p.stat().st_size} for p in ggufs
    ]
    mmprojs = [p for p in ggufs if p.name.lower().startswith("mmproj")]
    talkers = [p for p in ggufs if p not in mmprojs]
    # Prefer the documented smallest official quant, then Q8_0, then any.
    def _rank(p: Path) -> int:
        name = p.name.upper()
        for i, tag in enumerate(("Q4_K_M", "Q4_K", "Q8_0", "F16", "BF16")):
            if tag in name:
                return i
        return len(("Q4_K_M", "Q4_K", "Q8_0", "F16", "BF16"))

    if talkers:
        chosen = sorted(talkers, key=lambda p: (_rank(p), p.name))[0]
        info["talker_gguf"] = str(chosen)
        info["talker_size"] = chosen.stat().st_size
    else:
        info["missing"].append("talker GGUF (*.gguf, non-mmproj)")
    if mmprojs:
        def _mm_rank(p: Path) -> int:
            name = p.name.upper()
            for i, tag in enumerate(("Q8_0", "Q4_K_M", "BF16", "F16")):
                if tag in name:
                    return i
            return 99

        chosen = sorted(mmprojs, key=lambda p: (_mm_rank(p), p.name))[0]
        info["mmproj_gguf"] = str(chosen)
        info["mmproj_size"] = chosen.stat().st_size
    else:
        info["missing"].append("mmproj GGUF (mmproj-*.gguf projector/codec)")
    return info


def _wav_info(raw: bytes) -> dict[str, Any]:
    """Validate WAV bytes and report stream facts via the stdlib parser."""
    if len(raw) < 44 or raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
        raise ValueError(
            f"server response is not a WAV file ({len(raw)} bytes, "
            f"head={raw[:12]!r}); refusing to treat it as audio"
        )
    with wave.open(io.BytesIO(raw), "rb") as wf:
        frames = wf.getnframes()
        rate = wf.getframerate()
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
    if rate <= 0 or frames <= 0:
        raise ValueError(f"WAV has no frames (rate={rate}, frames={frames})")
    return {
        "sample_rate": int(rate),
        "channels": int(channels),
        "sampwidth": int(sampwidth),
        "num_samples": int(frames),
        "duration_seconds": frames / float(rate),
    }


def _wav_to_float32(raw: bytes) -> tuple[np.ndarray, int]:
    """Decode a PCM WAV to mono float32 (soundfile if present, else stdlib)."""
    try:
        import soundfile as sf

        samples, sr = sf.read(io.BytesIO(raw), dtype="float32", always_2d=True)
        mono = samples.mean(axis=1) if samples.shape[1] > 1 else samples[:, 0]
        return np.asarray(mono, dtype=np.float32), int(sr)
    except Exception:  # noqa: BLE001 - fall back to stdlib PCM16 decoding
        with wave.open(io.BytesIO(raw), "rb") as wf:
            rate = wf.getframerate()
            channels = wf.getnchannels()
            width = wf.getsampwidth()
            frames = wf.readframes(wf.getnframes())
        if width == 2:
            data = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
        elif width == 4:
            data = np.frombuffer(frames, dtype="<i4").astype(np.float32) / 2147483648.0
        elif width == 1:
            data = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
        else:
            raise ValueError(f"unsupported WAV sample width {width} bytes") from None
        if channels > 1:
            data = data[: (len(data) // channels) * channels].reshape(-1, channels).mean(axis=1)
        return np.asarray(data, dtype=np.float32), int(rate)


def _resample_linear(samples: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    if src_rate == dst_rate or samples.size == 0:
        return np.ascontiguousarray(samples, dtype=np.float32)
    duration = samples.size / float(src_rate)
    n_out = max(1, int(round(duration * dst_rate)))
    x_old = np.linspace(0.0, duration, num=samples.size, endpoint=False)
    x_new = np.linspace(0.0, duration, num=n_out, endpoint=False)
    return np.interp(x_new, x_old, samples).astype(np.float32)


class Qwen3TTSPlugin(TTSProvider):
    name = "tts_qwen3"
    version = "1.0.0"

    def __init__(
        self,
        server_exe: str | Path | None = None,
        model_dir: str | Path | None = None,
        port: int | None = None,
    ) -> None:
        self._explicit_exe = str(server_exe) if server_exe else None
        self._explicit_model_dir = Path(model_dir) if model_dir else None
        self.server_exe: Path | None = _find_server_exe(self._explicit_exe)
        self.model_dir: Path = self._explicit_model_dir or (_repo_root() / _MODEL_SUBDIR)
        self.port = int(port) if port else _DEFAULT_PORT
        self.lang = _DEFAULT_LANG
        # Single slot + small context by default: verified on b13331 that
        # llama-server's defaults (4 slots x 32768 unified KV) abort with
        # GGML_ASSERT(*p != NULL) in ggml_backend_sched_resize when the
        # TTS generation graph is first fitted, while -np 1 -c 4096
        # synthesizes correctly. Configurable via tts_qwen3 settings.
        self.parallel_slots = 1
        self.ctx_size = 4096
        self.ngl: int | None = None
        self.startup_timeout_seconds = 180.0
        self.request_timeout_seconds = 300.0
        self._proc: Any = None
        self._log_handle: Any = None
        self._log_path: Path | None = None
        self._lock = asyncio.Lock()
        self._start_error: str | None = None
        self._ctx: PluginContext | None = None
        # Test seam: synchronous subprocess factory (mirrors system_os).
        self.popen_factory: Callable[..., Any] = subprocess.Popen

    # ── configuration ──────────────────────────────────────────────────

    def _resolve_config(self, cfg: dict[str, Any]) -> None:
        if not self._explicit_exe:
            self.server_exe = _find_server_exe(cfg.get("llama_server_exe"))
        if not self._explicit_model_dir:
            env_dir = os.environ.get("JARVIS_QWEN3_TTS_MODEL_DIR", "").strip()
            if env_dir:
                self.model_dir = Path(env_dir)
            elif cfg.get("model_dir"):
                self.model_dir = Path(str(cfg["model_dir"]))
        env_port = os.environ.get("JARVIS_QWEN3_TTS_PORT", "").strip()
        if env_port:
            with contextlib.suppress(ValueError):
                self.port = int(env_port)
        elif cfg.get("port"):
            with contextlib.suppress(TypeError, ValueError):
                self.port = int(cfg["port"])
        if cfg.get("lang"):
            self.lang = str(cfg["lang"])
        if cfg.get("ngl") is not None:
            try:
                self.ngl = int(cfg["ngl"])
            except (TypeError, ValueError):
                self.ngl = None
        for key, attr in (("parallel", "parallel_slots"), ("ctx_size", "ctx_size")):
            if cfg.get(key) is not None:
                with contextlib.suppress(TypeError, ValueError):
                    setattr(self, attr, int(cfg[key]))
        for key, attr in (
            ("startup_timeout_seconds", "startup_timeout_seconds"),
            ("request_timeout_seconds", "request_timeout_seconds"),
        ):
            if cfg.get(key) is not None:
                with contextlib.suppress(TypeError, ValueError):
                    setattr(self, attr, float(cfg[key]))

    async def setup(self, context: PluginContext) -> None:
        self._ctx = context
        settings = context.settings or {}
        cfg = dict(settings.get("tts_qwen3") or {})
        cfg.update({f"qwen3_{k}": v for k, v in dict(settings.get("voice") or {}).items()
                    if k in ("port", "lang") and f"qwen3_{k}" not in cfg})
        self._resolve_config(cfg)
        logger.info(
            "Qwen3-TTS ready (lazy): exe=%s model_dir=%s port=%s",
            self.server_exe, self.model_dir, self.port,
        )

    async def teardown(self) -> None:
        await self.stop_server()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def _backend_label(self) -> str | None:
        if self.server_exe is None:
            return None
        parts = str(self.server_exe).lower().replace("\\", "/").split("/")
        for part in parts:
            if part in ("vulkan", "cpu"):
                return part
        return "custom"

    # ── status (never starts anything) ─────────────────────────────────

    def status(self) -> dict[str, Any]:
        """Honest availability report; does not start llama-server."""
        # Re-check the exe lazily (it may have been installed after setup).
        if self.server_exe is None or not Path(self.server_exe).is_file():
            self.server_exe = _find_server_exe(self._explicit_exe)
        models = _detect_models(self.model_dir)
        running = self._proc is not None and self._proc.poll() is None
        missing: list[str] = []
        if self.server_exe is None:
            missing.append("llama-server executable (looked in D:\\llama-server\\vulkan, D:\\llama-server\\cpu, $JARVIS_LLAMA_SERVER_EXE)")
        missing.extend(models["missing"])
        if self._start_error and not running:
            reason = self._start_error
        elif missing:
            reason = "missing: " + "; ".join(missing)
        else:
            reason = None
        return {
            "available": not missing,
            "reason": reason,
            "missing": missing,
            "running": bool(running),
            "pid": int(self._proc.pid) if running and getattr(self._proc, "pid", None) else None,
            "server_exe": str(self.server_exe) if self.server_exe else None,
            "backend": self._backend_label(),
            "model_dir": models["model_dir"],
            "talker_gguf": models["talker_gguf"],
            "talker_size": models["talker_size"],
            "mmproj_gguf": models["mmproj_gguf"],
            "mmproj_size": models["mmproj_size"],
            "model_files": models["files"],
            "port": self.port,
            "base_url": self.base_url,
            "lang": self.lang,
            "log_path": str(self._log_path) if self._log_path else None,
        }

    # ── llama-server subprocess lifecycle ──────────────────────────────

    def _server_command(self, models: dict[str, Any]) -> list[str]:
        assert self.server_exe is not None and models["talker_gguf"]
        cmd = [
            str(self.server_exe),
            "-m", str(models["talker_gguf"]),
            "--alias", "tts_qwen3",
            "--host", "127.0.0.1",
            "--port", str(self.port),
            "--tts-lang", self.lang,
            "-np", str(self.parallel_slots),
            "-c", str(self.ctx_size),
        ]
        if models["mmproj_gguf"]:
            cmd += ["--mmproj", str(models["mmproj_gguf"])]
        if self.ngl is not None:
            cmd += ["-ngl", str(self.ngl)]
        return cmd

    def _log_tail(self, limit: int = 3000) -> str:
        try:
            if self._log_path and self._log_path.is_file():
                text = self._log_path.read_text(encoding="utf-8", errors="replace")
                return text[-limit:].strip()
        except Exception:  # noqa: BLE001
            pass
        return ""

    async def _wait_until_healthy(self) -> bool:
        """Poll GET /health until ready, process death, or timeout."""
        import httpx

        deadline = time.time() + self.startup_timeout_seconds
        async with httpx.AsyncClient(timeout=httpx.Timeout(5.0)) as client:
            while time.time() < deadline:
                if self._proc is not None and self._proc.poll() is not None:
                    self._start_error = (
                        f"llama-server exited early with code {self._proc.poll()}; "
                        f"log tail: {self._log_tail() or '<no log output>'}"
                    )
                    return False
                try:
                    resp = await client.get(f"{self.base_url}/health")
                    if resp.status_code == 200:
                        return True
                except Exception:  # noqa: BLE001 - server not up yet
                    pass
                await asyncio.sleep(0.5)
        self._start_error = (
            f"llama-server did not become healthy within "
            f"{self.startup_timeout_seconds:.0f}s at {self.base_url}; "
            f"log tail: {self._log_tail() or '<no log output>'}"
        )
        return False

    async def start_server(self) -> bool:
        """Spawn llama-server if needed. Returns True when healthy."""
        async with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return True
            self._proc = None
            st = self.status()
            if not st["available"]:
                self._start_error = st["reason"]
                logger.warning("Qwen3-TTS unavailable: %s", self._start_error)
                return False
            models = _detect_models(self.model_dir)
            cmd = self._server_command(models)
            self._log_path = Path(tempfile.mkstemp(prefix="qwen3-tts-llama-", suffix=".log")[1])
            self._log_handle = open(self._log_path, "ab")  # noqa: SIM115 - kept for child stdout
            kwargs: dict[str, Any] = {
                "stdout": self._log_handle,
                "stderr": subprocess.STDOUT,
            }
            if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
                kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
            try:
                self._proc = self.popen_factory(cmd, **kwargs)
            except Exception as exc:  # noqa: BLE001
                self._start_error = f"failed to launch llama-server {cmd!r}: {exc}"
                logger.warning("Qwen3-TTS unavailable: %s", self._start_error)
                return False
            logger.info("llama-server started pid=%s port=%s log=%s", self._proc.pid, self.port, self._log_path)
            healthy = await self._wait_until_healthy()
            if not healthy:
                logger.warning("Qwen3-TTS server failed to start: %s", self._start_error)
                await self._stop_proc()
                return False
            self._start_error = None
            return True

    async def _stop_proc(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            with contextlib.suppress(Exception):
                proc.terminate()
            try:
                await asyncio.to_thread(proc.wait, 10)
            except Exception:  # noqa: BLE001
                with contextlib.suppress(Exception):
                    proc.kill()
        if self._log_handle is not None:
            with contextlib.suppress(Exception):
                self._log_handle.close()
            self._log_handle = None

    async def stop_server(self) -> None:
        async with self._lock:
            await self._stop_proc()

    async def _ensure_server_started(self) -> bool:
        if self._proc is not None and self._proc.poll() is None:
            return True
        return await self.start_server()

    # ── HTTP seam (fakeable in tests) ──────────────────────────────────

    async def _post_speech(self, payload: dict[str, Any]) -> bytes:
        """Real POST /v1/audio/speech; returns raw WAV bytes.

        One retry on a transport error while the server process is still
        alive: observed on llama.cpp b13331 (Vulkan) that the very first
        TTS generation occasionally resets the connection
        (``httpx.ReadError`` with an empty message) while the server
        stays up and serves the next request fine. HTTP error statuses
        are not retried — they are deterministic server answers.
        """
        import httpx

        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(self.request_timeout_seconds)
                ) as client:
                    resp = await client.post(
                        f"{self.base_url}/v1/audio/speech", json=payload
                    )
                    if resp.status_code != 200:
                        raise RuntimeError(
                            f"llama-server /v1/audio/speech returned HTTP "
                            f"{resp.status_code}: {resp.text[:500]}"
                        )
                    return resp.content
            except httpx.TransportError as exc:
                last_exc = exc
                if self._proc is None or self._proc.poll() is not None:
                    raise
                logger.warning(
                    "Qwen3-TTS speech request transport error (attempt %s): %r; retrying once",
                    attempt + 1, exc,
                )
                await asyncio.sleep(0.5)
        assert last_exc is not None  # loop always runs at least once
        raise last_exc

    # ── core synthesis ─────────────────────────────────────────────────

    async def _synthesize_wav(
        self, text: str, voice: str | None = None
    ) -> tuple[bytes, dict[str, Any]]:
        if not text or not str(text).strip():
            raise ValueError("text is empty")
        if not await self._ensure_server_started():
            raise RuntimeError(self._start_error or "llama-server unavailable")
        payload: dict[str, Any] = {
            "model": "tts_qwen3",
            "input": text,
            "response_format": "wav",
            "lang": self.lang,
        }
        if voice:
            payload["voice"] = voice
        raw = await self._post_speech(payload)
        info = _wav_info(raw)  # raises honestly on non-audio replies
        return raw, info

    # ── TTSProvider interface ──────────────────────────────────────────

    async def synthesize(self, text: str, voice: str | None = None) -> SynthesisResult:
        try:
            raw, info = await self._synthesize_wav(text, voice=voice)
            samples, sr = _wav_to_float32(raw)
        except Exception as exc:  # noqa: BLE001
            logger.error("Qwen3-TTS synthesis failed: %s", exc)
            return SynthesisResult(
                audio=np.array([], dtype=np.float32), sample_rate=SAMPLE_RATE
            )
        native_duration = float(info["duration_seconds"])
        if sr != SAMPLE_RATE:
            samples = _resample_linear(samples, sr, SAMPLE_RATE)
            sr = SAMPLE_RATE
        return SynthesisResult(
            audio=samples,
            sample_rate=sr,
            duration_seconds=len(samples) / sr if sr else native_duration,
        )

    async def synthesize_stream(
        self, text_chunks: AsyncIterator[str], voice: str | None = None
    ) -> AsyncIterator[SynthesisResult]:
        async for text in text_chunks:
            yield await self.synthesize(text, voice=voice)

    async def speak(self, text: str, voice: str | None = None) -> None:
        result = await self.synthesize(text, voice=voice)
        if len(result.audio) == 0:
            logger.warning("Qwen3-TTS speak: no audio synthesized, nothing played")
            return
        try:
            import sounddevice as sd

            await asyncio.to_thread(lambda: (sd.play(result.audio, samplerate=result.sample_rate), sd.wait()))
        except Exception as exc:  # noqa: BLE001
            logger.error("Qwen3-TTS playback unavailable (synthesis succeeded): %s", exc)

    async def stop(self) -> None:
        # Playback is a single blocking sounddevice call in speak(); there
        # is no stream to cancel. The server itself is stopped only by
        # teardown()/stop_server() so a barge-in does not kill the model.
        return None

    # ── tools ──────────────────────────────────────────────────────────

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name="tts_qwen3.synthesize",
                description=(
                    "Synthesize text to speech with Qwen3-TTS GGUF served by a "
                    "lazily-started local llama-server subprocess. Starts "
                    "llama-server on first use. Returns WAV audio as base64 "
                    "plus its duration; on any failure returns success=False "
                    "with a concrete reason and no audio (never fake audio)."
                ),
                handler=self._tool_synthesize,
                parameters={
                    "type": "object",
                    "properties": {
                        "text": {
                            "type": "string",
                            "description": "Text to synthesize",
                        },
                        "voice": {
                            "type": "string",
                            "description": (
                                "Optional voice name from GET /props of the "
                                "server. Omit for the model default (Qwen3-TTS "
                                "Base has no predefined voices; OpenAI names "
                                "like 'alloy' are not mapped by llama.cpp)."
                            ),
                        },
                    },
                    "required": ["text"],
                },
                safety="safe",
                category="voice",
            ),
            ToolSpec(
                name="tts_qwen3.status",
                description=(
                    "Report llama-server executable, Qwen3-TTS GGUF/mmproj "
                    "files, port and running state without starting the server."
                ),
                handler=self._tool_status,
                parameters={"type": "object", "properties": {}, "required": []},
                safety="safe",
                category="voice",
            ),
        ]

    async def _tool_synthesize(
        self, text: str, voice: str | None = None
    ) -> dict[str, Any]:
        start = time.time()
        try:
            raw, info = await self._synthesize_wav(text, voice=voice)
        except ValueError as exc:
            return {
                "success": False,
                "reason": str(exc),
                "error": str(exc),
                "audio_b64": "",
                "duration_seconds": 0.0,
                "sample_rate": None,
                "channels": None,
                "format": "wav",
                "voice": voice,
                "text": text,
                "elapsed_seconds": time.time() - start,
                "status": self.status(),
            }
        except Exception as exc:  # noqa: BLE001
            # Some transport errors (e.g. connection reset when the server
            # process dies mid-generation) stringify to "". Never report a
            # blank reason: fall back to the type plus the server log tail.
            message = str(exc).strip() or (
                f"{type(exc).__name__} with empty message "
                f"(server running={self._proc is not None and self._proc.poll() is None}); "
                f"llama-server log tail: {self._log_tail() or '<no log output>'}"
            )
            return {
                "success": False,
                "reason": message,
                "error": message,
                "audio_b64": "",
                "duration_seconds": 0.0,
                "sample_rate": None,
                "channels": None,
                "format": "wav",
                "voice": voice,
                "text": text,
                "elapsed_seconds": time.time() - start,
                "status": self.status(),
            }
        return {
            "success": True,
            "reason": None,
            "error": None,
            "audio_b64": base64.b64encode(raw).decode("ascii"),
            "audio_bytes": len(raw),
            "duration_seconds": float(info["duration_seconds"]),
            "sample_rate": int(info["sample_rate"]),
            "channels": int(info["channels"]),
            "num_samples": int(info["num_samples"]),
            "format": "wav",
            "voice": voice,
            "text": text,
            "lang": self.lang,
            "model": Path(str(_detect_models(self.model_dir)["talker_gguf"])).name,
            "elapsed_seconds": time.time() - start,
            "status": self.status(),
        }

    async def _tool_status(self) -> dict[str, Any]:
        return self.status()


# Export the plugin class for discovery
Plugin = Qwen3TTSPlugin

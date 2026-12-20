"""
Vision-language (VLM) plugin — Qwen3-VL-2B-Instruct GGUF via llama-cpp-python.

Local-first and lazy: weights are loaded from
``models/vision/qwen3-vl-2b`` on first use only, and are never downloaded by
this plugin. When the GGUF model, its ``mmproj`` projector, or the
``llama_cpp`` runtime is missing, the plugin reports ``available: false``
with a concrete ``reason`` instead of crashing the kernel.

Verified against llama-cpp-python 0.3.38: multimodal inference uses a chat
handler constructed with ``clip_model_path=<mmproj>`` passed to
``Llama(chat_handler=...)``, followed by an OpenAI-style chat completion
whose user message carries ``{"type": "image_url", "image_url": {"url":
"data:image/...;base64,..."}}`` content. The primary handler for Qwen3-VL
is ``MTMDChatHandler`` (the modern llama.cpp ``mtmd`` path, as used by
``llama-mtmd-cli``); ``Qwen25VLChatHandler`` is kept as an automatic
fallback when ``vision_vlm.chat_handler`` is ``"auto"`` (the default).

GPU offload (``n_gpu_layers``)
-------------------------------
Set via the constructor or settings ``vision_vlm.n_gpu_layers``:

* ``0`` (the code default) — CPU inference. Slow but the safe default.
* ``99`` (or any positive int) — offload that many layers. Verified
  2026-12-15 on this machine (AMD Radeon Vega 8 iGPU, Vulkan wheel,
  ``llama_supports_gpu_offload() == True``): offload definitely
  engages — llama.cpp logs ``offloaded 29/29 layers to GPU``,
  ``Vulkan0 model buffer size = 1050.43 MiB`` and
  ``mtmd_backends: using Vulkan0 backend`` (vs ``0/29`` / CPU backend
  at 0 layers). Describing a generated 640x420 test image
  (``JARVIS VLM PROOF 42`` + red rectangle + blue oval,
  ``max_tokens=256``, temperature 0, ``mtmd`` handler), end-to-end
  plugin ``inference_ms`` was *unstable* across repeated pairs on
  this shared laptop: CPU 142196 vs GPU-99 77745 in a contended
  first pair, but CPU 47997 vs GPU-99 66435 vs GPU-14 68407 in a
  later pair. Internal llama.cpp token rates favoured the GPU
  (prompt/backend eval ~33/25 tokens/s vs ~12/14 on CPU), yet the
  plugin wall clock did not reliably follow on this UMA iGPU, so
  no end-to-end speedup is claimed. Partial offload (14 layers,
  ``offloaded 14/29``) also engaged Vulkan for the vision encoder.
* ``"auto"`` (or ``-1``) — probe GPU-offload support
  (``llama_supports_gpu_offload``, injectable via ``gpu_probe`` for
  tests); when supported, try 99 layers first and, on a Python-level
  load failure, retry the same handler on CPU with a warning log.
  The resolved layer count and any fallback reason are reported in
  ``model_status()`` / tool results (``active_n_gpu_layers``,
  ``gpu_fallback_reason``). An explicit ``0``/``99`` is honoured
  as-is: no silent fallback changes an operator's explicit setting.

The default deliberately stays ``0``: the same machine crashed with a
native ``GGML_ASSERT`` abort (exit ``0xC0000409`` during
``sched_reserve``) when several llama contexts were co-resident and RAM
was exhausted, and a native abort cannot be caught by the Python
``"auto"`` fallback. Operators who want to try Vulkan offload on this
machine should set ``vision_vlm.n_gpu_layers: "auto"`` (or ``99``)
explicitly and compare ``inference_ms`` on their own workload —
the benchmarks above do not justify changing the safe CPU default.

OCR uses a tight default budget (128 tokens, see :meth:`VLMVisionPlugin.ocr`):
at 512 the model loops the extracted line to the cap on simple images.
At 128, on the test image above, OCR returned exactly
``JARVIS VLM PROOF 42`` plus two short colour words — no looping.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import importlib.util
import io
import logging
import os
import time
from pathlib import Path
from typing import Any, Callable, Optional

from jarvis_one.platform.paths import MODELS_DIR, REPO_ROOT
from jarvis_one.platform.plugin import JarvisPlugin, PluginContext, ToolSpec

logger = logging.getLogger("jarvis_one.plugins.vision_vlm")

#: Official HuggingFace repo the default weights come from.
SOURCE_REPO = "Qwen/Qwen3-VL-2B-Instruct-GGUF"
MODEL_FILENAME = "Qwen3VL-2B-Instruct-Q4_K_M.gguf"
MMPROJ_FILENAME = "mmproj-Qwen3VL-2B-Instruct-F16.gguf"
DEFAULT_MODEL_DIR = MODELS_DIR / "vision" / "qwen3-vl-2b"
MODEL_DISPLAY_NAME = "Qwen3-VL-2B-Instruct (GGUF Q4_K_M)"

DEFAULT_DESCRIBE_PROMPT = (
    "Describe this image in detail. Mention any visible text exactly as "
    "written, the main objects or subjects, their colours and positions, "
    "and the overall scene."
)
DEFAULT_OCR_PROMPT = (
    "Extract all visible text from this image exactly as written. Output "
    "only the extracted text, preserving line breaks and reading order. "
    "If there is no visible text, output nothing."
)
SYSTEM_PROMPT = "You are a helpful assistant."

#: Handler kinds in preference order for ``chat_handler="auto"``.
_AUTO_HANDLER_ORDER = ("mtmd", "qwen25vl", "llava15")

#: ``n_gpu_layers`` value requesting probe-and-fall-back GPU offload.
GPU_AUTO = "auto"
#: Layer count tried first in auto mode (llama.cpp caps it at the model depth).
AUTO_GPU_LAYERS = 99


def parse_n_gpu_layers(value: Any) -> int | str:
    """Normalise an ``n_gpu_layers`` setting to a non-negative int or ``"auto"``.

    Accepts ints, numeric strings, ``"auto"`` and ``-1`` (the llama.cpp
    convention for "offload everything", here mapped to the auto mode).
    Raises ``ValueError`` for anything else (including bools).
    """
    if isinstance(value, bool):
        raise ValueError(f"invalid n_gpu_layers {value!r}: expected a non-negative int or 'auto'")
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("auto", "-1"):
            return GPU_AUTO
        try:
            value = int(text)
        except ValueError as exc:
            raise ValueError(
                f"invalid n_gpu_layers {value!r}: expected a non-negative int or 'auto'"
            ) from exc
    elif isinstance(value, float):
        if not value.is_integer():
            raise ValueError(f"invalid n_gpu_layers {value!r}: expected a non-negative int or 'auto'")
        value = int(value)
    else:
        try:
            value = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"invalid n_gpu_layers {value!r}: expected a non-negative int or 'auto'"
            ) from exc
    if value == -1:
        return GPU_AUTO
    if value < 0:
        raise ValueError(f"invalid n_gpu_layers {value!r}: expected a non-negative int or 'auto'")
    return int(value)


def _positive_token_budget(value: Any, default: int) -> int:
    """Return ``value`` as a token budget, or ``default`` when not positive.

    ``None``/bools/non-numeric values and zero/negative budgets all fall
    back to ``default`` so an explicit ``max_tokens=0`` (or a negative
    value passed straight through to llama.cpp) can never silently
    widen OCR to the describe-sized default or worse.
    """
    if isinstance(value, bool) or value is None:
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def _config_int(cfg: dict[str, Any], key: str, default: int) -> int:
    """``cfg[key]`` as int, keeping ``default`` (with a warning) if invalid."""
    if key not in cfg:
        return default
    raw = cfg[key]
    if not isinstance(raw, bool):
        try:
            return int(raw)
        except (TypeError, ValueError):
            pass
    logger.warning("Ignoring invalid vision_vlm.%s=%r; keeping %r", key, raw, default)
    return default


def _config_float(cfg: dict[str, Any], key: str, default: float) -> float:
    """``cfg[key]`` as float, keeping ``default`` (with a warning) if invalid."""
    if key not in cfg:
        return default
    raw = cfg[key]
    if not isinstance(raw, bool):
        try:
            return float(raw)
        except (TypeError, ValueError):
            pass
    logger.warning("Ignoring invalid vision_vlm.%s=%r; keeping %r", key, raw, default)
    return default


def probe_gpu_offload_supported() -> bool:
    """True when the installed llama.cpp build can offload layers to a GPU.

    Best-effort and side-effect-light: any import/backend failure is
    reported as ``False`` so auto mode degrades to CPU instead of raising.
    """
    try:
        from llama_cpp.llama_cpp import llama_supports_gpu_offload  # noqa: PLC0415

        return bool(llama_supports_gpu_offload())
    except Exception as exc:  # noqa: BLE001 - probe must never break loading
        logger.warning("GPU offload probe failed (%s); assuming no GPU offload", exc)
        return False


def _resolve(path_value: str | Path) -> Path:
    path = Path(path_value)
    if path.is_absolute():
        return path
    candidate = REPO_ROOT / path
    if candidate.exists():
        return candidate
    under_models = MODELS_DIR / path
    if under_models.exists():
        return under_models
    return candidate


def _file_info(path: Optional[Path]) -> dict[str, Any]:
    if path is None:
        return {"path": None, "filename": None, "exists": False, "size_bytes": None}
    exists = path.is_file()
    return {
        "path": str(path),
        "filename": path.name,
        "exists": exists,
        "size_bytes": path.stat().st_size if exists else None,
    }


def decode_image_bytes(image_b64: str) -> tuple[bytes, str]:
    """Decode a raw-base64 or ``data:`` URL image into ``(bytes, mime)``.

    Raises ``ValueError`` for empty/invalid payloads so tool handlers can
    report ``available: false`` with an ``invalid image`` reason.
    """
    if not image_b64 or not isinstance(image_b64, str):
        raise ValueError("empty image payload")
    text = image_b64.strip()
    mime = "image/png"
    if text.startswith("data:"):
        header, _, encoded = text.partition(",")
        if not encoded:
            raise ValueError("empty data URL payload")
        mime = header[5:].split(";")[0] or mime
        text = encoded
    compact = "".join(text.split())
    if not compact:
        raise ValueError("empty image payload")
    # Tolerate missing padding; reject anything that is not base64.
    compact += "=" * (-len(compact) % 4)
    try:
        raw = base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"invalid base64 image: {exc}") from exc
    if not raw:
        raise ValueError("empty image payload")
    return raw, mime


def sniff_mime(raw: bytes, fallback: str = "image/png") -> str:
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    if raw.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if raw.startswith(b"BM"):
        return "image/bmp"
    return fallback


def prepare_image(raw: bytes, mime: str, max_side: int) -> tuple[str, dict[str, Any]]:
    """Return ``(data_url, info)`` for the vision model.

    When Pillow is available the image is decoded, converted to RGB,
    thumbnailed to ``max_side`` (CPU inference stays tractable) and
    re-encoded as PNG; that also *validates* the payload is a real image.
    Without Pillow the original bytes are passed through unchanged.
    """
    info: dict[str, Any] = {"width": None, "height": None, "resized": False}
    try:
        from PIL import Image  # noqa: PLC0415 - optional but normally present
    except ImportError:
        sniffed = sniff_mime(raw, mime)
        url = f"data:{sniffed};base64," + base64.b64encode(raw).decode("ascii")
        return url, info

    with Image.open(io.BytesIO(raw)) as img:
        img.load()
        info["width"], info["height"] = img.size
        converted = img.convert("RGB")
        if max_side and max(converted.size) > max_side:
            converted.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
            info["resized"] = True
            info["width"], info["height"] = converted.size
        buffer = io.BytesIO()
        converted.save(buffer, format="PNG")
    png = buffer.getvalue()
    url = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
    return url, info


def _strip_think_text(text: str) -> str:
    """Remove completed or truncated ``<think>...</think>`` sections from VLM text."""
    import re  # noqa: PLC0415

    cleaned = re.sub(r"<think>[\s\S]*?</think>\s*", "", text or "", flags=re.IGNORECASE)
    if "<think>" in cleaned.lower():
        cleaned = re.sub(r"<think>[\s\S]*$", "", cleaned, flags=re.IGNORECASE)
    return cleaned.strip()


def extract_chat_content(response: Any) -> str:
    """Pull the assistant text out of a chat-completion response.

    Handles the llama-cpp-python dict shape, plain strings, OpenAI-style
    content-part lists, and attribute-style response objects.
    """
    if response is None:
        return ""
    if isinstance(response, str):
        return _strip_think_text(response)
    choices = response.get("choices") if isinstance(response, dict) else getattr(response, "choices", None)
    if not choices:
        return ""
    choice = choices[0]
    message = choice.get("message") if isinstance(choice, dict) else getattr(choice, "message", None)
    if message is None and isinstance(choice, dict):
        # Completion-style fallback: {"choices": [{"text": ...}]}
        return _strip_think_text(str(choice.get("text") or ""))
    content = message.get("content") if isinstance(message, dict) else getattr(message, "content", None)
    if isinstance(content, str):
        return _strip_think_text(content)
    if isinstance(content, (list, tuple)):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                parts.append(str(part.get("text") or ""))
            else:
                parts.append(str(getattr(part, "text", "") or ""))
        return _strip_think_text("".join(parts))
    return _strip_think_text(str(content or ""))


class VLMVisionPlugin(JarvisPlugin):
    """Qwen3-VL image description / OCR exposed as ``vlm.*`` tools."""

    name = "vision_vlm"
    version = "1.0.0"
    capabilities = ("vision", "vision_language", "ocr", "image_description")

    def __init__(
        self,
        loader: Any = None,
        handler_factory: Optional[Callable[..., Any]] = None,
        model_path: Optional[str] = None,
        mmproj_path: Optional[str] = None,
        model_dir: Optional[str] = None,
        n_gpu_layers: Any = 0,
        gpu_probe: Optional[Callable[[], bool]] = None,
    ) -> None:
        # Injectable seams for tests (mirrors GGUFChatBackend._loader).
        self._loader = loader
        self._handler_factory = handler_factory
        self._gpu_probe = gpu_probe
        self.model_path = model_path
        self.mmproj_path = mmproj_path
        self.model_dir = model_dir
        self.n_ctx = 4096
        self.n_threads = 0  # 0 = llama.cpp default
        # 0 = CPU by default (slow but honest; see module docstring for the
        # measured Vulkan numbers behind opting into a positive int / "auto").
        self.n_gpu_layers: int | str = parse_n_gpu_layers(n_gpu_layers)
        self._active_n_gpu_layers: Optional[int] = None
        self._gpu_fallback_reason: Optional[str] = None
        self._gpu_offload_supported: Optional[bool] = None  # cached probe result
        self.max_tokens = 512
        self.temperature = 0.2
        self.chat_handler = "auto"
        self.max_image_side = 1024
        self.api_base: Optional[str] = None
        self.api_model: str = "vision_vlm"
        self.api_timeout: float = 165.0
        self._api_transport: Any = None
        self._api_last_check: float = 0.0
        self._api_available: bool = False
        self.model: Any = None
        self._active_handler: Optional[str] = None
        self._forced_handler: Optional[str] = None
        self.error: Optional[str] = None
        self._load_lock: Optional[asyncio.Lock] = None
        self._ctx: Optional[PluginContext] = None

    # ── lifecycle ──────────────────────────────────────────────────────

    async def setup(self, context: PluginContext) -> None:
        self._ctx = context
        self._load_lock = asyncio.Lock()
        settings = context.settings or {}
        cfg: dict[str, Any] = {}
        for key in ("vision_vlm", "vlm"):
            value = settings.get(key)
            if isinstance(value, dict):
                cfg.update(value)
        if self.model_path is None:
            self.model_path = cfg.get("model_path") or cfg.get("path") or cfg.get("model")
        if self.mmproj_path is None:
            self.mmproj_path = (
                cfg.get("mmproj_path")
                or cfg.get("mmproj")
                or cfg.get("projector")
                or cfg.get("clip_model_path")
            )
        if self.model_dir is None:
            self.model_dir = cfg.get("model_dir") or cfg.get("dir")
        self.n_ctx = _config_int(cfg, "n_ctx", self.n_ctx)
        self.n_threads = _config_int(cfg, "n_threads", self.n_threads)
        if "n_gpu_layers" in cfg or "gpu_layers" in cfg:
            raw_gpu_layers = cfg.get("n_gpu_layers", cfg.get("gpu_layers"))
            try:
                self.n_gpu_layers = parse_n_gpu_layers(raw_gpu_layers)
            except ValueError as exc:
                # Bad user config must not crash the kernel: keep prior value.
                logger.warning("Ignoring invalid vision_vlm.n_gpu_layers=%r: %s", raw_gpu_layers, exc)
        self.max_tokens = _config_int(cfg, "max_tokens", self.max_tokens)
        self.temperature = _config_float(cfg, "temperature", self.temperature)
        self.chat_handler = str(cfg.get("chat_handler") or cfg.get("handler") or self.chat_handler)
        self.max_image_side = _config_int(cfg, "max_image_side", self.max_image_side)
        swap_cfg = dict((settings.get("model_backends") or {}).get("llama_swap") or {})
        env_swap = (os.environ.get("JARVIS_LLAMA_SWAP_URL") or "").strip()
        if cfg.get("api_base"):
            self.api_base = str(cfg["api_base"])
        elif swap_cfg.get("enabled") or env_swap:
            self.api_base = env_swap or str(swap_cfg.get("base_url") or "http://127.0.0.1:8080/v1")
        if cfg.get("api_model"):
            self.api_model = str(cfg["api_model"])
        self.api_timeout = float(cfg.get("api_timeout", self.api_timeout))
        logger.info(
            "VLM plugin ready: handler=%s n_ctx=%s n_gpu_layers=%s api_base=%s (lazy load)",
            self.chat_handler, self.n_ctx, self.n_gpu_layers, self.api_base or "local-in-process",
        )

    def unload(self) -> bool:
        """Release the loaded VLM Llama instance + projector from RAM/VRAM."""
        import gc  # noqa: PLC0415

        had = self.model is not None
        if self.model is not None:
            old = self.model
            self.model = None
            del old
        self._active_handler = None
        self._active_n_gpu_layers = None
        if had:
            gc.collect()
            logger.info("Unloaded VLM model to free UMA/VRAM memory")
        return had

    async def teardown(self) -> None:
        self.unload()
        self._gpu_fallback_reason = None

    # ── file / runtime resolution ──────────────────────────────────────

    def _default_dir(self) -> Path:
        if self.model_dir:
            return _resolve(self.model_dir)
        return DEFAULT_MODEL_DIR

    def _find_in(self, directory: Path, exact: str, pattern: str, exclude_mmproj: bool) -> Optional[Path]:
        exact_path = directory / exact
        if exact_path.is_file():
            return exact_path
        if not directory.is_dir():
            return None
        candidates = sorted(directory.glob(pattern))
        if exclude_mmproj:
            candidates = [c for c in candidates if not c.name.startswith("mmproj")]
        for candidate in candidates:
            if candidate.is_file():
                return candidate
        return None

    def _resolve_files(
        self,
    ) -> tuple[Optional[Path], Optional[Path], Path, Optional[Path], Optional[Path], Optional[Path], Optional[Path]]:
        """Return (model, mmproj, dir, configured_model, configured_mmproj,
        missing_model, missing_mmproj).

        An explicitly configured ``model_path``/``mmproj_path`` that cannot
        be found is reported via ``missing_*`` and NOT masked by a
        substitute file discovered in the model dir: silently loading a
        different GGUF than the operator asked for would be dishonest.
        A bare filename is also looked up inside the model dir.
        """
        directory = self._default_dir()
        configured_model: Optional[Path] = None
        configured_mmproj: Optional[Path] = None
        missing_model: Optional[Path] = None
        missing_mmproj: Optional[Path] = None

        if self.model_path:
            resolved = _resolve(self.model_path)
            if resolved.is_file():
                configured_model = resolved
            elif resolved.is_dir():
                directory = resolved
            else:
                in_dir = directory / Path(self.model_path).name
                if in_dir.is_file():
                    configured_model = in_dir
                else:
                    missing_model = resolved

        model = configured_model or (
            None
            if missing_model is not None
            else self._find_in(
                directory, MODEL_FILENAME, "Qwen3VL-2B-Instruct-*.gguf", exclude_mmproj=True
            )
            or self._find_in(directory, MODEL_FILENAME, "*.gguf", exclude_mmproj=True)
        )
        search_dir = model.parent if model is not None else directory

        if self.mmproj_path:
            resolved = _resolve(self.mmproj_path)
            if resolved.is_file():
                configured_mmproj = resolved
            else:
                in_dir = search_dir / Path(self.mmproj_path).name
                if in_dir.is_file():
                    configured_mmproj = in_dir
                else:
                    missing_mmproj = resolved

        mmproj = configured_mmproj or (
            None
            if missing_mmproj is not None
            else self._find_in(
                search_dir, MMPROJ_FILENAME, "mmproj-*.gguf", exclude_mmproj=False
            )
        )
        return (
            model, mmproj, directory, configured_model, configured_mmproj,
            missing_model, missing_mmproj,
        )

    def _runtime_installed(self) -> bool:
        return self._loader is not None or importlib.util.find_spec("llama_cpp") is not None

    def _handler_order(self) -> tuple[str, ...]:
        if self._forced_handler:
            return (self._forced_handler,)
        requested = str(self.chat_handler or "auto").strip().lower()
        if requested == "auto":
            return _AUTO_HANDLER_ORDER
        if requested in ("qwen2vl", "qwen25-vl", "qwen25vl"):
            return ("qwen25vl",)
        if requested in ("llava", "llava15", "llava-1.5"):
            return ("llava15",)
        if requested in ("mtmd", "multimodal"):
            return ("mtmd",)
        return (requested,)

    def model_status(self) -> dict[str, Any]:
        model, mmproj, directory, _, _, missing_model, missing_mmproj = self._resolve_files()
        has_runtime = self._runtime_installed()
        model_present = model is not None and model.is_file()
        mmproj_present = mmproj is not None and mmproj.is_file()
        available = has_runtime and model_present and mmproj_present
        if available:
            reason = (
                "Qwen3-VL GGUF model and mmproj projector are present; "
                "the model loads lazily on first use"
            )
        else:
            missing: list[str] = []
            if not model_present:
                if missing_model is not None:
                    missing.append(
                        f"configured model_path not found: {missing_model} "
                        f"(explicitly configured; not falling back to a substitute in {directory})"
                    )
                else:
                    missing.append(
                        f"GGUF model not found in {directory} "
                        f"(expected {MODEL_FILENAME} from {SOURCE_REPO})"
                    )
            if not mmproj_present:
                if missing_mmproj is not None:
                    missing.append(
                        f"configured mmproj_path not found: {missing_mmproj} "
                        f"(explicitly configured; not falling back to a substitute in {directory})"
                    )
                else:
                    missing.append(
                        f"mmproj projector not found in {directory} "
                        f"(expected {MMPROJ_FILENAME} from {SOURCE_REPO})"
                    )
            if not has_runtime:
                missing.append(
                    "llama-cpp-python is not installed; "
                    "install requirements/models.txt (Vulkan wheel on Windows)"
                )
            reason = "; ".join(missing)
        return {
            "plugin": self.name,
            "available": available,
            "reason": reason,
            "error": self.error,
            "model": MODEL_DISPLAY_NAME,
            "model_filename": model.name if model else MODEL_FILENAME,
            "loaded": self.model is not None,
            "model_path": str(model) if model else None,
            "mmproj_path": str(mmproj) if mmproj else None,
            "model_dir": str(directory),
            "runtime_installed": has_runtime,
            "model_present": model_present,
            "mmproj_present": mmproj_present,
            "source_repo": SOURCE_REPO,
            "files": [_file_info(model or missing_model), _file_info(mmproj or missing_mmproj)],
            "chat_handler": self.chat_handler,
            "active_handler": self._active_handler,
            "n_ctx": self.n_ctx,
            "n_threads": self.n_threads,
            "n_gpu_layers": self.n_gpu_layers,
            "gpu_layers_mode": (
                "auto" if self.n_gpu_layers == GPU_AUTO
                else "offload" if int(self.n_gpu_layers) > 0 else "cpu"
            ),
            "active_n_gpu_layers": self._active_n_gpu_layers,
            "gpu_offload_supported": self._gpu_offload_supported,
            "gpu_fallback_reason": self._gpu_fallback_reason,
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            "backend": "llama-cpp-python",
        }

    # ── loading / inference (sync parts run in an executor) ────────────

    def _gpu_auto_requested(self) -> bool:
        return self.n_gpu_layers == GPU_AUTO

    def _gpu_supported(self) -> bool:
        """Cached GPU-offload probe (injectable via ``gpu_probe`` for tests)."""
        if self._gpu_offload_supported is None:
            if self._gpu_probe is not None:
                try:
                    self._gpu_offload_supported = bool(self._gpu_probe())
                except Exception as exc:  # noqa: BLE001 - probe must never break loading
                    logger.warning("GPU offload probe failed (%s); assuming no GPU offload", exc)
                    self._gpu_offload_supported = False
            else:
                self._gpu_offload_supported = probe_gpu_offload_supported()
        return self._gpu_offload_supported

    def _resolve_n_gpu_layers(self, override: Optional[int] = None) -> int:
        """Resolve the configured ``n_gpu_layers`` to the int for this load.

        ``"auto"`` resolves to ``AUTO_GPU_LAYERS`` when the probe reports
        GPU offload support, else ``0``. Explicit values pass through.
        """
        if override is not None:
            return int(override)
        if self._gpu_auto_requested():
            return AUTO_GPU_LAYERS if self._gpu_supported() else 0
        return int(self.n_gpu_layers)

    def _make_handler(self, kind: str, mmproj: Path, n_gpu_layers: int = 0) -> Any:
        if self._handler_factory is not None:
            return self._handler_factory(clip_model_path=str(mmproj))
        from llama_cpp.llama_chat_format import (  # noqa: PLC0415 - optional dependency
            Llava15ChatHandler,
            MTMDChatHandler,
            Qwen25VLChatHandler,
        )

        if kind == "mtmd":
            return MTMDChatHandler(
                clip_model_path=str(mmproj),
                verbose=False,
                use_gpu=bool(n_gpu_layers),
            )
        if kind == "qwen25vl":
            return Qwen25VLChatHandler(clip_model_path=str(mmproj), verbose=False)
        if kind == "llava15":
            return Llava15ChatHandler(clip_model_path=str(mmproj), verbose=False)
        raise ValueError(f"unknown chat handler {kind!r}")

    def _load_llama_class(self) -> Any:
        if self._loader is not None:
            return self._loader
        from llama_cpp import Llama  # noqa: PLC0415 - optional dependency

        return Llama

    def _load_sync(self, handler_kind: str, n_gpu_layers: Optional[int] = None) -> Any:
        model, mmproj, directory, _, _, missing_model, missing_mmproj = self._resolve_files()
        if model is None:
            where = f"configured model_path not found: {missing_model}" if missing_model else f"GGUF model not found in {directory}"
            raise FileNotFoundError(where)
        if mmproj is None:
            where = f"configured mmproj_path not found: {missing_mmproj}" if missing_mmproj else f"mmproj projector not found in {directory}"
            raise FileNotFoundError(where)
        resolved_layers = self._resolve_n_gpu_layers(n_gpu_layers)
        llama_cls = self._load_llama_class()
        handler = self._make_handler(handler_kind, mmproj, resolved_layers)
        kwargs: dict[str, Any] = {
            "model_path": str(model),
            "chat_handler": handler,
            "n_ctx": int(self.n_ctx),
            "n_gpu_layers": resolved_layers,
            "verbose": False,
        }
        if self.n_threads:
            kwargs["n_threads"] = int(self.n_threads)
        if self._loader is None:
            try:
                from jarvis_one.platform.chat_backends import register_external_model, release_loaded_ggufs  # noqa: PLC0415

                register_external_model(self)
                release_loaded_ggufs()
            except Exception:  # noqa: BLE001
                pass
        logger.info(
            "Loading VLM %s via %s handler n_gpu_layers=%s%s (mmproj=%s)",
            model.name, handler_kind, resolved_layers,
            " (auto)" if self._gpu_auto_requested() and n_gpu_layers is None else "",
            mmproj.name,
        )
        llm_inst = llama_cls(**kwargs)
        if self._loader is None:
            try:
                meta = getattr(llm_inst, "metadata", None)
                tmpl = meta.get("tokenizer.chat_template") if isinstance(meta, dict) else None
                if isinstance(tmpl, str) and "enable_thinking" in tmpl and "{% set enable_thinking" not in tmpl:
                    meta["tokenizer.chat_template"] = "{% set enable_thinking = false %}" + tmpl
            except Exception:  # noqa: BLE001
                pass
        return llm_inst

    async def _ensure_model(self) -> bool:
        """Load the model on first use. Returns True when ready. Never raises."""
        if self.model is not None:
            return True
        if self._load_lock is None:
            self._load_lock = asyncio.Lock()
        async with self._load_lock:
            if self.model is not None:
                return True
            status = self.model_status()
            if not status["available"]:
                self.error = status["reason"]
                return False
            loop = asyncio.get_running_loop()
            last_error: Optional[Exception] = None
            for kind in self._handler_order():
                resolved_layers = self._resolve_n_gpu_layers()
                try:
                    self.model = await loop.run_in_executor(None, self._load_sync, kind, resolved_layers)
                    self._active_handler = kind
                    self._active_n_gpu_layers = resolved_layers
                    self._gpu_fallback_reason = None
                    self.error = None
                    logger.info(
                        "VLM model loaded with %s handler (n_gpu_layers=%s)", kind, resolved_layers
                    )
                    return True
                except Exception as exc:  # noqa: BLE001 - try fallback / next handler / report honestly
                    last_error = exc
                    self.model = None
                    if self._gpu_auto_requested() and resolved_layers > 0:
                        # Auto mode only: one CPU retry with the same handler,
                        # before giving up on this handler. (A native abort
                        # such as GGML_ASSERT cannot be caught here — see the
                        # module docstring — this covers Python-level failures.)
                        logger.warning(
                            "VLM GPU offload load failed via %s handler "
                            "(n_gpu_layers=%s): %s; falling back to CPU (n_gpu_layers=0)",
                            kind, resolved_layers, exc,
                        )
                        try:
                            self.model = await loop.run_in_executor(None, self._load_sync, kind, 0)
                        except Exception as fallback_exc:  # noqa: BLE001
                            last_error = fallback_exc
                            self._gpu_fallback_reason = (
                                f"GPU offload load failed via {kind} handler "
                                f"(n_gpu_layers={resolved_layers}): {exc}; "
                                f"CPU fallback also failed: {fallback_exc}"
                            )
                            logger.warning("VLM CPU fallback via %s handler also failed: %s", kind, fallback_exc)
                            if self._handler_factory is not None or self._loader is not None:
                                break  # injected seam: stop after the deterministic attempts
                            continue
                        self._active_handler = kind
                        self._active_n_gpu_layers = 0
                        self._gpu_fallback_reason = (
                            f"GPU offload load failed via {kind} handler "
                            f"(n_gpu_layers={resolved_layers}): {exc}; fell back to CPU"
                        )
                        self.error = None
                        logger.info("VLM model loaded with %s handler on CPU (GPU fallback)", kind)
                        return True
                    if self._handler_factory is not None or self._loader is not None:
                        break  # injected seam: a single attempt keeps tests deterministic
                    logger.warning("VLM load via %s handler failed: %s", kind, exc)
            self._active_n_gpu_layers = None
            self.error = f"model load failed: {last_error}"
            logger.warning("VLM model unavailable: %s", last_error)
            return False

    def _chat_sync(self, data_url: str, prompt: str, max_tokens: int, temperature: float) -> str:
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            },
        ]
        response = self.model.create_chat_completion(
            messages=messages,
            max_tokens=int(max_tokens),
            temperature=float(temperature),
        )
        return extract_chat_content(response)

    async def _probe_api(self) -> bool:
        if self._loader is not None or self._handler_factory is not None or not self.api_base:
            return False
        if time.time() - self._api_last_check <= 5.0:
            return self._api_available
        from jarvis_one.platform.chat_backends import _get_keepalive_async_client  # noqa: PLC0415

        client, should_close = _get_keepalive_async_client(self.api_base, 1.5, transport=self._api_transport)
        try:
            resp = await client.get(self.api_base.rstrip("/") + "/models", timeout=1.5)
            if resp.status_code == 200:
                data = resp.json()
                ids = [str(item.get("id") or "") for item in (data.get("data") or []) if isinstance(item, dict)]
                self._api_available = self.api_model in ids
            else:
                self._api_available = False
        except Exception:  # noqa: BLE001
            self._api_available = False
        finally:
            if should_close:
                await client.aclose()
        self._api_last_check = time.time()
        return self._api_available

    async def _chat_api(self, data_url: str, prompt: str, max_tokens: int, temperature: float) -> str:
        from jarvis_one.platform.chat_backends import _get_keepalive_async_client  # noqa: PLC0415

        payload = {
            "model": self.api_model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ],
                },
            ],
            "max_tokens": int(max_tokens),
            "temperature": float(temperature),
            "chat_template_kwargs": {"enable_thinking": False},
        }
        client, should_close = _get_keepalive_async_client(
            str(self.api_base), float(self.api_timeout), transport=self._api_transport
        )
        try:
            resp = await client.post(str(self.api_base).rstrip("/") + "/chat/completions", json=payload)
            resp.raise_for_status()
            return extract_chat_content(resp.json())
        finally:
            if should_close:
                await client.aclose()

    async def _run_vision(
        self,
        image_b64: str,
        prompt: str,
        *,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        max_side: Optional[int] = None,
    ) -> dict[str, Any]:
        try:
            raw, mime = decode_image_bytes(image_b64)
            effective_side = int(max_side) if max_side is not None else int(self.max_image_side)
            data_url, info = prepare_image(raw, mime, effective_side)
        except Exception as exc:  # noqa: BLE001
            return {"available": False, "error": f"invalid image: {exc}", "reason": f"invalid image: {exc}", "text": ""}

        tokens = _positive_token_budget(max_tokens, _positive_token_budget(self.max_tokens, 512))
        temp = float(self.temperature if temperature is None else temperature)

        if await self._probe_api():
            if self.model is not None:
                self.unload()
            start_api = time.perf_counter()
            try:
                text = await self._chat_api(data_url, prompt, tokens, temp)
                elapsed_ms = (time.perf_counter() - start_api) * 1000.0
                _, mmproj, _, _, _, _, _ = self._resolve_files()
                return {
                    "available": True,
                    "error": None,
                    "reason": None,
                    "text": text,
                    "content": text,
                    "prompt": prompt,
                    "model": self.api_model,
                    "handler": "llama-swap",
                    "backend": "llama-swap",
                    "n_gpu_layers": -1,
                    "active_n_gpu_layers": -1,
                    "gpu_fallback_reason": None,
                    "inference_ms": elapsed_ms,
                    "image": {**info, "mime": "image/png", "size_bytes": len(raw)},
                    "mmproj": mmproj.name if mmproj else None,
                }
            except Exception as exc:  # noqa: BLE001
                self._api_last_check = 0.0
                logger.warning("llama-swap VLM call failed (%s); falling back to local MTMD", exc)

        if not await self._ensure_model():
            reason = self.error or self.model_status()["reason"]
            return {"available": False, "error": reason, "reason": reason, "text": ""}
        loop = asyncio.get_running_loop()
        start = time.perf_counter()
        try:
            text = await loop.run_in_executor(None, self._chat_sync, data_url, prompt, tokens, temp)
        except Exception as exc:  # noqa: BLE001
            # Automatic retries with the remaining handlers (auto mode
            # only), in order: e.g. an mtmd-incompatible projector may
            # still work via a legacy CLIP handler and vice versa. Every
            # remaining kind is tried, not just the next one.
            order = self._handler_order()
            idx = order.index(self._active_handler) if self._active_handler in order else -1
            if self._handler_factory is not None or self._loader is not None or idx < 0 or idx + 1 >= len(order):
                reason = f"inference failed: {exc}"
                self.error = reason
                return {"available": False, "error": reason, "reason": reason, "text": ""}
            errors = [f"{self._active_handler}: {exc}"]
            text = ""
            succeeded = False
            try:
                for next_kind in order[idx + 1:]:
                    self._forced_handler = next_kind
                    self.model = None
                    self._active_handler = None
                    self._active_n_gpu_layers = None
                    if not await self._ensure_model():
                        errors.append(f"{next_kind}: {self.error or 'model load failed'}")
                        continue
                    try:
                        text = await loop.run_in_executor(None, self._chat_sync, data_url, prompt, tokens, temp)
                        succeeded = True
                        break
                    except Exception as retry_exc:  # noqa: BLE001
                        errors.append(f"{next_kind}: {retry_exc}")
                        continue
            finally:
                self._forced_handler = None
            if not succeeded:
                reason = "inference failed: " + "; ".join(errors)
                self.error = reason
                # No handler could run inference: drop the last-loaded
                # (failing) model so the next call restarts from the
                # primary handler instead of reusing a broken one.
                self.model = None
                self._active_handler = None
                self._active_n_gpu_layers = None
                return {"available": False, "error": reason, "reason": reason, "text": ""}
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        _, mmproj, _, _, _, _, _ = self._resolve_files()
        return {
            "available": True,
            "error": None,
            "reason": None,
            "text": text,
            "content": text,
            "prompt": prompt,
            "model": MODEL_DISPLAY_NAME,
            "handler": self._active_handler,
            "n_gpu_layers": self._active_n_gpu_layers,
            "active_n_gpu_layers": self._active_n_gpu_layers,
            "gpu_fallback_reason": self._gpu_fallback_reason,
            "inference_ms": elapsed_ms,
            "image": {**info, "mime": "image/png", "size_bytes": len(raw)},
            "mmproj": mmproj.name if mmproj else None,
        }

    # ── public helpers ─────────────────────────────────────────────────

    async def describe(
        self,
        image_b64: str,
        prompt: Optional[str] = None,
        *,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
    ) -> dict[str, Any]:
        describe_side = min(int(self.max_image_side or 768), 768) if int(self.max_image_side or 0) > 0 else 768
        result = await self._run_vision(
            image_b64, prompt or DEFAULT_DESCRIBE_PROMPT,
            max_tokens=max_tokens, temperature=temperature, max_side=describe_side,
        )
        result.setdefault("description", result.get("text", ""))
        if result.get("available"):
            result["description"] = result["text"]
        return result

    async def ocr(
        self,
        image_b64: str,
        prompt: Optional[str] = None,
        *,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
    ) -> dict[str, Any]:
        # OCR defaults to a tight token budget: at 512 the model loops the
        # extracted line to the cap on simple images (verified live).
        result = await self._run_vision(
            image_b64, prompt or DEFAULT_OCR_PROMPT,
            max_tokens=_positive_token_budget(max_tokens, 128),
            temperature=temperature,
        )
        result.setdefault("ocr_text", result.get("text", ""))
        if result.get("available"):
            result["ocr_text"] = result["text"]
        return result

    # ── tools ──────────────────────────────────────────────────────────

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name="vlm.status",
                description=(
                    "Report Qwen3-VL backend status: whether the llama_cpp "
                    "runtime, GGUF model and mmproj projector are present, "
                    "with a concrete reason when unavailable."
                ),
                handler=self._tool_status,
                parameters={"type": "object", "properties": {}, "required": []},
                safety="safe",
                category="vision",
            ),
            ToolSpec(
                name="vlm.describe",
                description=(
                    "Describe a base64-encoded image (JPEG/PNG) with the local "
                    "Qwen3-VL model, answering the given prompt about the image."
                ),
                handler=self._tool_describe,
                parameters={
                    "type": "object",
                    "properties": {
                        "image_b64": {
                            "type": "string",
                            "description": "Base64-encoded (or data URL) JPEG/PNG image bytes",
                        },
                        "prompt": {
                            "type": "string",
                            "description": "Question/instruction about the image (default: detailed description)",
                        },
                        "max_tokens": {"type": "integer"},
                        "temperature": {"type": "number"},
                    },
                    "required": ["image_b64"],
                },
                safety="safe",
                category="vision",
            ),
            ToolSpec(
                name="vlm.ocr",
                description="Extract all visible text from a base64-encoded image with Qwen3-VL.",
                handler=self._tool_ocr,
                parameters={
                    "type": "object",
                    "properties": {
                        "image_b64": {
                            "type": "string",
                            "description": "Base64-encoded (or data URL) JPEG/PNG image bytes",
                        },
                        "prompt": {
                            "type": "string",
                            "description": "Optional OCR instruction override",
                        },
                        "max_tokens": {"type": "integer"},
                        "temperature": {"type": "number"},
                    },
                    "required": ["image_b64"],
                },
                safety="safe",
                category="vision",
            ),
        ]

    async def _tool_status(self) -> dict[str, Any]:
        local = self.model_status()
        if await self._probe_api():
            return {
                "available": True, "reason": None, "backend": "llama-swap",
                "model": self.api_model, "local": local,
            }
        return local

    async def _tool_describe(
        self,
        image_b64: str,
        prompt: Optional[str] = None,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
    ) -> dict[str, Any]:
        return await self.describe(
            image_b64, prompt=prompt, max_tokens=max_tokens, temperature=temperature
        )

    async def _tool_ocr(
        self,
        image_b64: str,
        prompt: Optional[str] = None,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
    ) -> dict[str, Any]:
        return await self.ocr(
            image_b64, prompt=prompt, max_tokens=max_tokens, temperature=temperature
        )


# Export the plugin class for discovery
Plugin = VLMVisionPlugin

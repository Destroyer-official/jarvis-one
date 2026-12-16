"""
PaddleOCR-VL document parsing plugin — isolated subprocess runtime.

PaddleOCR-VL (0.9B VLM + PP-DocLayoutV2 layout model, pipeline ``v1``) runs
in a *separate* Python process against an isolated pip ``--target`` install
(``artifacts/paddle-env``) with its own model cache
(``artifacts/paddle-cache``). The main JARVIS venv is never polluted and
``paddleocr`` is never imported by this process; see ``README.md`` in this
directory for the exact install commands and the 2026 Windows/cp312 evidence.

Verified live on this machine (Windows, Python 3.12, CPU): cold start with
model download ~775 s, warm-cache CPU inference on a 1200x800 synthetic
document ~190 s. CPU is slow — the default timeout is generous on purpose.

When the isolated env or the downloaded weights are missing, the plugin
reports ``available: false`` with the exact missing piece and the install
command, instead of crashing the kernel.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import os
import shutil
import subprocess  # noqa: S404 - this plugin's job is running the isolated worker
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from jarvis_one.platform.paths import ARTIFACTS_DIR, REPO_ROOT
from jarvis_one.platform.plugin import JarvisPlugin, PluginContext, ToolSpec

logger = logging.getLogger("jarvis_one.plugins.document_paddleocr")

#: HF repo for the v1 pipeline (PaddleOCR-VL-0.9B VLM). paddlex downloads
#: ``PaddlePaddle/PaddleOCR-VL`` from HuggingFace first (see worker cache).
SOURCE_REPO = "PaddlePaddle/PaddleOCR-VL"
VL_MODEL_NAME = "PaddleOCR-VL"
VL_WEIGHTS_FILENAME = "model.safetensors"
LAYOUT_MODEL_NAME = "PP-DocLayoutV2"
LAYOUT_WEIGHTS_FILENAME = "inference.pdiparams"
DEFAULT_PIPELINE_VERSION = "v1"
DEFAULT_DEVICE = "cpu"
#: Cold start downloads ~2.4 GB of weights, then CPU inference is slow.
DEFAULT_TIMEOUT_S = 1800

_WINDOWS_VENV_PYTHON = ARTIFACTS_DIR / "venv" / "Scripts" / "python.exe"
INSTALL_HINT = (
    "install the isolated runtime (never into the main venv): "
    'artifacts\\venv\\Scripts\\python.exe -m pip install --target artifacts\\paddle-env '
    '"paddlepaddle==3.3.1" && artifacts\\venv\\Scripts\\python.exe -m pip install --target '
    'artifacts\\paddle-env "paddleocr[doc-parser]>=3.8.0,<3.9.0" '
    "(then run one parse to download the ~2.4 GB of model weights)"
)


def _resolve(path_value: str | Path) -> Path:
    path = Path(path_value)
    if path.is_absolute():
        return path
    return REPO_ROOT / path


def _default_python() -> Path:
    if os.name == "nt":
        return _WINDOWS_VENV_PYTHON
    return Path(sys.executable)


def _file_info(path: Path) -> dict[str, Any]:
    exists = path.is_file()
    return {
        "path": str(path),
        "filename": path.name,
        "exists": exists,
        "size_bytes": path.stat().st_size if exists else None,
    }


def decode_image_bytes(image_b64: str) -> tuple[bytes, str]:
    """Decode a raw-base64 or ``data:`` URL image into ``(bytes, mime)``."""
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
    if raw.startswith(b"BM"):
        return "image/bmp"
    return fallback


def validate_image(raw: bytes, mime: str) -> dict[str, Any]:
    """Validate that the payload is a real image; return size/mime info."""
    info: dict[str, Any] = {"width": None, "height": None, "size_bytes": len(raw)}
    try:
        from PIL import Image  # noqa: PLC0415 - Pillow is a core dependency
    except ImportError:
        info["mime"] = sniff_mime(raw, mime)
        return info
    import io  # noqa: PLC0415

    with Image.open(io.BytesIO(raw)) as img:
        img.load()
        info["width"], info["height"] = img.size
        info["mime"] = sniff_mime(raw, mime)
    return info


def _subprocess_runner(cmd: list[str], env: dict[str, str], timeout_s: float) -> Any:
    """Default synchronous runner seam (mirrors ``system_os``'s run_factory)."""
    return subprocess.run(  # noqa: S603 - fixed argv built by this plugin
        cmd, env=env, capture_output=True, text=True, timeout=timeout_s, check=False
    )


class DocumentPaddleOCRPlugin(JarvisPlugin):
    """PaddleOCR-VL document-structure extraction via an isolated subprocess."""

    name = "document_paddleocr"
    version = "1.0.0"
    capabilities = ("document_parsing", "ocr", "document_structure")

    def __init__(
        self,
        runner: Callable[[list[str], dict[str, str], float], Any] | None = None,
        python_path: str | None = None,
        paddle_env: str | None = None,
        cache_home: str | None = None,
    ) -> None:
        # Injectable seams for tests (no real subprocess / no paddle import).
        self._runner = runner or _subprocess_runner
        self.python_path = python_path
        self.paddle_env = paddle_env
        self.cache_home = cache_home
        self.pipeline_version = DEFAULT_PIPELINE_VERSION
        self.device = DEFAULT_DEVICE
        self.timeout_s = float(DEFAULT_TIMEOUT_S)
        self.error: str | None = None
        self._ctx: PluginContext | None = None

    # ── lifecycle ──────────────────────────────────────────────────────

    async def setup(self, context: PluginContext) -> None:
        self._ctx = context
        settings = context.settings or {}
        cfg: dict[str, Any] = {}
        for key in ("document_paddleocr", "paddleocr_vl", "paddleocr"):
            value = settings.get(key)
            if isinstance(value, dict):
                cfg.update(value)
        if self.python_path is None:
            self.python_path = cfg.get("python_path") or cfg.get("python")
        if self.paddle_env is None:
            self.paddle_env = cfg.get("paddle_env") or cfg.get("env_path")
        if self.cache_home is None:
            self.cache_home = cfg.get("cache_home") or cfg.get("model_cache")
        self.pipeline_version = str(cfg.get("pipeline_version", self.pipeline_version))
        self.device = str(cfg.get("device", self.device))
        if cfg.get("timeout_s") is not None:
            self.timeout_s = float(cfg["timeout_s"])
        logger.info(
            "PaddleOCR-VL plugin ready: python=%s pipeline=%s device=%s (lazy subprocess)",
            self.python_path or _default_python(),
            self.pipeline_version,
            self.device,
        )

    async def teardown(self) -> None:
        self._ctx = None

    # ── path resolution / status ───────────────────────────────────────

    def _python(self) -> Path:
        return _resolve(self.python_path) if self.python_path else _default_python()

    def _env_dir(self) -> Path:
        return _resolve(self.paddle_env) if self.paddle_env else ARTIFACTS_DIR / "paddle-env"

    def _cache_dir(self) -> Path:
        return (
            _resolve(self.cache_home)
            if self.cache_home
            else ARTIFACTS_DIR / "paddle-cache"
        )

    def _worker_path(self) -> Path:
        return Path(__file__).resolve().parent / "worker.py"

    def model_status(self) -> dict[str, Any]:
        python = self._python()
        env_dir = self._env_dir()
        cache_dir = self._cache_dir()
        official = cache_dir / "official_models"
        vl_weights = official / VL_MODEL_NAME / VL_WEIGHTS_FILENAME
        layout_dir = official / LAYOUT_MODEL_NAME
        layout_weights = layout_dir / LAYOUT_WEIGHTS_FILENAME

        python_ok = python.is_file()
        paddle_ok = (env_dir / "paddle" / "__init__.py").is_file()
        paddleocr_ok = (env_dir / "paddleocr" / "__init__.py").is_file()
        paddlex_ok = (env_dir / "paddlex" / "__init__.py").is_file()
        vl_ok = vl_weights.is_file()
        layout_ok = layout_weights.is_file() or (
            layout_dir.is_dir() and any(layout_dir.glob("inference.*"))
        )
        env_ok = paddle_ok and paddleocr_ok and paddlex_ok
        available = python_ok and env_ok and vl_ok and layout_ok

        missing: list[str] = []
        if not python_ok:
            missing.append(f"isolated-env python not found at {python}")
        if not paddle_ok:
            missing.append(f"paddlepaddle not found under {env_dir}")
        if not paddleocr_ok:
            missing.append(f"paddleocr not found under {env_dir}")
        if not paddlex_ok:
            missing.append(f"paddlex not found under {env_dir}")
        if not vl_ok:
            missing.append(
                f"VLM weights not found at {vl_weights} (from {SOURCE_REPO}, ~1.9 GB)"
            )
        if not layout_ok:
            missing.append(f"layout model not found under {layout_dir} (~214 MB)")
        if available:
            reason = (
                "isolated paddle-env and downloaded PaddleOCR-VL weights are present; "
                "parsing runs lazily in a subprocess on first use"
            )
        else:
            reason = "; ".join(missing) + "; to fix: " + INSTALL_HINT

        return {
            "plugin": self.name,
            "available": available,
            "reason": reason,
            "error": self.error,
            "model": "PaddleOCR-VL-0.9B (pipeline v1) + PP-DocLayoutV2",
            "source_repo": SOURCE_REPO,
            "pipeline_version": self.pipeline_version,
            "device": self.device,
            "timeout_s": self.timeout_s,
            "python_path": str(python),
            "python_exists": python_ok,
            "paddle_env": str(env_dir),
            "paddle_env_ok": env_ok,
            "paddlepaddle_ok": paddle_ok,
            "paddleocr_ok": paddleocr_ok,
            "paddlex_ok": paddlex_ok,
            "cache_home": str(cache_dir),
            "vl_weights": _file_info(vl_weights),
            "layout_weights": _file_info(layout_weights),
            "vl_weights_present": vl_ok,
            "layout_weights_present": layout_ok,
            "worker_path": str(self._worker_path()),
            "backend": "paddleocr[doc-parser] in isolated pip --target env, subprocess",
            "install_hint": INSTALL_HINT,
        }

    # ── subprocess execution ───────────────────────────────────────────

    def _build_cmd_env(
        self,
        image_path: Path,
        out_dir: Path,
        envelope_path: Path,
        pipeline_version: str | None = None,
    ) -> tuple[list[str], dict[str, str]]:
        cmd = [
            str(self._python()),
            "-S",
            str(self._worker_path()),
            "--image",
            str(image_path),
            "--out-dir",
            str(out_dir),
            "--envelope",
            str(envelope_path),
            "--pipeline-version",
            pipeline_version or self.pipeline_version,
            "--device",
            self.device,
        ]
        env = dict(os.environ)
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = str(self._env_dir()) + (
            (os.pathsep + existing) if existing else ""
        )
        env["PADDLE_PDX_CACHE_HOME"] = str(self._cache_dir())
        # Never let paddlex phone home to a different cache than configured.
        env.pop("PADDLE_PDX_MODEL_SOURCE", None)
        return cmd, env

    def _run_sync(self, cmd: list[str], env: dict[str, str], timeout_s: float) -> Any:
        return self._runner(cmd, env, timeout_s)

    async def parse(
        self,
        image_b64: str | None = None,
        *,
        image_path: str | None = None,
        pipeline_version: str | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        """Parse one document image into Markdown + structured blocks."""
        raw: bytes
        mime = "image/png"
        if image_path:
            source = _resolve(image_path)
            if not source.is_file():
                reason = f"image file not found: {source}"
                return {"available": False, "error": reason, "reason": reason, "markdown": "", "blocks": []}
            raw = source.read_bytes()
        elif image_b64:
            try:
                raw, mime = decode_image_bytes(image_b64)
            except Exception as exc:  # noqa: BLE001
                reason = f"invalid image: {exc}"
                return {"available": False, "error": reason, "reason": reason, "markdown": "", "blocks": []}
        else:
            reason = "no image supplied: pass image_b64 or image_path"
            return {"available": False, "error": reason, "reason": reason, "markdown": "", "blocks": []}

        try:
            info = validate_image(raw, mime)
        except Exception as exc:  # noqa: BLE001
            reason = f"invalid image: {exc}"
            return {"available": False, "error": reason, "reason": reason, "markdown": "", "blocks": []}

        status = self.model_status()
        if not status["available"]:
            self.error = status["reason"]
            return {
                "available": False,
                "error": status["reason"],
                "reason": status["reason"],
                "markdown": "",
                "blocks": [],
                "status": status,
            }

        chosen_pipeline = pipeline_version or self.pipeline_version
        chosen_timeout = float(timeout_s) if timeout_s is not None else self.timeout_s
        tmp_dir = Path(tempfile.mkdtemp(prefix="jarvis-paddleocr-"))
        try:
            suffix = {"image/jpeg": ".jpg", "image/webp": ".webp", "image/bmp": ".bmp"}.get(
                info.get("mime", mime), ".png"
            )
            image_file = tmp_dir / f"input{suffix}"
            image_file.write_bytes(raw)
            out_dir = tmp_dir / "out"
            envelope_path = tmp_dir / "envelope.json"
            cmd, env = self._build_cmd_env(
                image_file, out_dir, envelope_path, pipeline_version=chosen_pipeline
            )
            loop = asyncio.get_running_loop()
            start = time.perf_counter()
            try:
                completed = await loop.run_in_executor(
                    None, self._run_sync, cmd, env, chosen_timeout
                )
            except subprocess.TimeoutExpired:
                reason = (
                    f"paddleocr-vl subprocess timed out after {chosen_timeout:.0f}s "
                    "(cold model download + CPU inference is slow; warm-cache "
                    "parsing is much faster). Raise timeout_s or pre-warm the cache "
                    "with one parse."
                )
                self.error = reason
                return {"available": False, "error": reason, "reason": reason, "markdown": "", "blocks": []}
            except Exception as exc:  # noqa: BLE001
                reason = f"paddleocr-vl subprocess failed to run: {exc}"
                self.error = reason
                return {"available": False, "error": reason, "reason": reason, "markdown": "", "blocks": []}
            elapsed_s = time.perf_counter() - start

            envelope: dict[str, Any] = {}
            if envelope_path.is_file():
                try:
                    envelope = json.loads(envelope_path.read_text(encoding="utf-8"))
                except Exception as exc:  # noqa: BLE001
                    envelope = {"error": f"worker envelope unreadable: {exc}"}
            returncode = getattr(completed, "returncode", 1)
            if returncode != 0 or not envelope.get("available"):
                tail = "\n".join(
                    part
                    for part in (
                        str(getattr(completed, "stderr", "") or "")[-3000:],
                        str(getattr(completed, "stdout", "") or "")[-3000:],
                    )
                    if part.strip()
                )
                detail = envelope.get("error") or envelope.get("traceback_tail") or tail
                reason = (
                    f"paddleocr-vl worker failed (exit {returncode}): {detail or 'no output'}"
                )
                self.error = reason
                logger.warning("PaddleOCR-VL worker failed: %s", detail)
                return {"available": False, "error": reason, "reason": reason, "markdown": "", "blocks": []}

            self.error = None
            return {
                "available": True,
                "error": None,
                "reason": None,
                "markdown": envelope.get("markdown", ""),
                "text": envelope.get("markdown", ""),
                "blocks": envelope.get("blocks", []),
                "n_results": envelope.get("n_results"),
                "predict_seconds": envelope.get("predict_seconds"),
                "pipeline_version": chosen_pipeline,
                "device": self.device,
                "model": "PaddleOCR-VL-0.9B (pipeline v1) + PP-DocLayoutV2",
                "inference_seconds": round(elapsed_s, 3),
                "image": info,
            }
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    # ── tools ──────────────────────────────────────────────────────────

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name="document_paddleocr.status",
                description=(
                    "Report PaddleOCR-VL isolated-runtime status: python, "
                    "paddle-env packages and downloaded model weights, with a "
                    "concrete reason and install command when unavailable."
                ),
                handler=self._tool_status,
                parameters={"type": "object", "properties": {}, "required": []},
                safety="safe",
                category="document",
            ),
            ToolSpec(
                name="document_paddleocr.parse",
                description=(
                    "Parse a document image (base64 or local path) with the "
                    "local PaddleOCR-VL-0.9B pipeline in an isolated "
                    "subprocess; returns Markdown text plus ordered content "
                    "blocks (title/text/table/...). CPU inference is slow "
                    "(minutes per page); cold start also downloads weights."
                ),
                handler=self._tool_parse,
                parameters={
                    "type": "object",
                    "properties": {
                        "image_b64": {
                            "type": "string",
                            "description": "Base64-encoded (or data URL) PNG/JPEG document image",
                        },
                        "image_path": {
                            "type": "string",
                            "description": "Local path to a document image (alternative to image_b64)",
                        },
                        "pipeline_version": {
                            "type": "string",
                            "description": "PaddleOCR-VL pipeline version (default v1 = 0.9B)",
                        },
                        "timeout_s": {
                            "type": "number",
                            "description": "Subprocess timeout override in seconds",
                        },
                    },
                    "required": [],
                },
                safety="safe",
                category="document",
            ),
        ]

    async def _tool_status(self) -> dict[str, Any]:
        return self.model_status()

    async def _tool_parse(
        self,
        image_b64: str | None = None,
        image_path: str | None = None,
        pipeline_version: str | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        return await self.parse(
            image_b64,
            image_path=image_path,
            pipeline_version=pipeline_version,
            timeout_s=timeout_s,
        )


# Export the plugin class for discovery
Plugin = DocumentPaddleOCRPlugin

"""
OmniParser v2 GUI-grounding plugin — interactive-element detection + captioning.

Uses the official Microsoft OmniParser-v2.0 weights from Hugging Face
(``microsoft/OmniParser-v2.0``, ungated):

* detector: ``icon_detect/model.pt`` (40,623,819 bytes, single ``icon``
  class) loaded with Ultralytics ``YOLO`` — the detection stage of upstream
  OmniParser v2 (``predict_yolo`` in microsoft/OmniParser ``util/utils.py``).
* captioner (optional): ``icon_caption/model.safetensors`` (Florence-2-base-ft
  fine-tune, 1,083,916,964 bytes, sha256 ``01b934b0...a9680f233`` — downloaded
  and hash-verified, then removed: see below) with processor/tokenizer files
  taken from ``microsoft/Florence-2-base``. Captions would be produced per
  detected crop with the ``<CAPTION>`` prompt, mirroring upstream
  ``get_parsed_content_icon``.

  Proven incompatible with this environment's ``transformers`` 5.27.1 (see
  README.md for the three exact errors): the checkpoint is a remote-code
  checkpoint (``auto_map`` + ``text_config.model_type="florence2_language"``,
  upstream keys ``language_model.model.*``). Native loading rejects the
  config / fails in the processor, upstream remote code crashes on 5.x, and
  force-loading natively would silently mismatch weights. The captioner
  therefore refuses to load loudly instead of fabricating captions; in this
  environment grounding runs detector-only with empty, explicitly-labelled
  captions.

Local-first and lazy, like the sibling vision plugins: weights are read from
``models/vision/omniparser`` and are never downloaded by this plugin. Models
load on first use only. When the detector weights are missing the tools
report ``available: false`` with the expected path; when only the captioner
is missing/fails, grounding still returns the real detected boxes with empty
captions and says so explicitly — captions are never fabricated. Query
ranking is a transparent caption-token-overlap score; with no captions (or
no query) no match is claimed and ``best_match`` stays ``null``.

Upstream's OCR stage (EasyOCR/PaddleOCR boxes merged into the element list)
is deliberately not wired: those packages are heavyweight and not installed
here, so text inside an element is only available via Florence captions.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import io
import json
import logging
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from jarvis_one.platform.paths import MODELS_DIR
from jarvis_one.platform.plugin import JarvisPlugin, PluginContext, ToolSpec

logger = logging.getLogger("jarvis_one.plugins.vision_omniparser")

#: Official Hugging Face repo the default weights come from (ungated, MIT
#: model card; the Ultralytics detector checkpoint itself ships under AGPL
#: per upstream's README/license note).
SOURCE_REPO = "microsoft/OmniParser-v2.0"
CAPTION_PROCESSOR_REPO = "microsoft/Florence-2-base"
DETECTOR_RELATIVE_PATH = Path("icon_detect") / "model.pt"
CAPTION_RELATIVE_DIR = Path("icon_caption")
CAPTION_WEIGHTS_FILENAME = "model.safetensors"
CAPTION_PROCESSOR_FILES = (
    "preprocessor_config.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "vocab.json",
)
DEFAULT_WEIGHTS_DIR = MODELS_DIR / "vision" / "omniparser"
DEFAULT_DETECTOR_PATH = DEFAULT_WEIGHTS_DIR / DETECTOR_RELATIVE_PATH
DEFAULT_CAPTION_DIR = DEFAULT_WEIGHTS_DIR / CAPTION_RELATIVE_DIR

#: Ordered detector discovery candidates (highest preference first).
#: ``icon_detect_v3/model.pt`` is Microsoft's MIT-licensed YOLOv9-E TorchScript
#: release inside ``microsoft/OmniParser-v2.0``; ``icon_detect_v2/model.pt`` is
#: an optional local v2 path alias; ``icon_detect/model.pt`` is the default
#: Ultralytics YOLOv8 AGPL-3.0 checkpoint.
DETECTOR_CANDIDATES: tuple[dict[str, Any], ...] = (
    {
        "id": "icon_detect_v3",
        "relative_path": Path("icon_detect_v3") / "model.pt",
        "repo_id": SOURCE_REPO,
        "backend": "torchscript",
        "license": "MIT",
        "optional": True,
        "note": "MIT-licensed YOLOv9-E TorchScript detector (torch.jit.load)",
    },
    {
        "id": "icon_detect_v2",
        "relative_path": Path("icon_detect_v2") / "model.pt",
        "repo_id": SOURCE_REPO,
        "backend": "ultralytics",
        "license": "AGPL-3.0",
        "optional": True,
        "note": "Optional v2 path alias under icon_detect_v2/model.pt",
    },
    {
        "id": "icon_detect",
        "relative_path": Path("icon_detect") / "model.pt",
        "repo_id": SOURCE_REPO,
        "backend": "ultralytics",
        "license": "AGPL-3.0",
        "optional": False,
        "note": "Default OmniParser v2.0 YOLOv8 detector",
    },
)

#: Sizes (bytes) and SHA-256 of the official files, verified at download
#: time against the HF LFS oids (detector) / recomputed locally (captioner).
EXPECTED_DETECTOR_SIZE = 40_623_819
EXPECTED_DETECTOR_SHA256 = "dab3d4351ad00b035db829909a4db98354d5a90f6990e4ac00222a9a95d4bf57"
EXPECTED_CAPTION_SIZE = 1_083_916_964

_DEFAULT_CONFIDENCE = 0.1
_DEFAULT_IOU = 0.7
_DEFAULT_CAPTION_BATCH_SIZE = 8
_CAPTION_PROMPT = "<CAPTION>"
_CAPTION_CROP_SIZE = 64  # upstream resizes crops to 64x64 before captioning
_CONTAINMENT_THRESHOLD = 0.9  # upstream remove_overlap_new threshold

#: Seam signatures (sync; executed in an executor thread):
#: detector_fn(pil_image, confidence, iou) -> list of raw element dicts with
#: keys ``bbox_xyxy`` (4 floats), ``confidence`` (float), optional
#: ``class_name``. caption_fn(list_of_pil_crops) -> list of caption strings.
DetectorFn = Callable[..., list[dict[str, Any]]]
CaptionFn = Callable[[list[Any]], list[str]]


# ─────────────────────────────────────────────────────────────────────────────
# Pure helpers (unit-testable without any model weights)
# ─────────────────────────────────────────────────────────────────────────────

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def tokenize_text(text: str) -> list[str]:
    """Lowercase alphanumeric tokens of ``text`` (for query/caption overlap)."""
    return _TOKEN_RE.findall((text or "").lower())


def query_score(caption: str, query: str) -> float:
    """Fraction of distinct query tokens present in ``caption`` (0..1).

    Deliberately trivial and transparent: it is a lexical overlap score,
    not a semantic matcher. An empty caption always scores 0, so with no
    captioner no element can be claimed as a query match.
    """
    query_tokens = set(tokenize_text(query))
    if not query_tokens:
        return 0.0
    caption_tokens = set(tokenize_text(caption))
    return len(query_tokens & caption_tokens) / len(query_tokens)


def _box_area(box: list[float]) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def _intersection_area(a: list[float], b: list[float]) -> float:
    width = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    height = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    return width * height


def filter_contained_boxes(
    elements: list[dict[str, Any]],
    containment_threshold: float = _CONTAINMENT_THRESHOLD,
) -> list[dict[str, Any]]:
    """Drop a box when a *smaller* box is >=threshold contained inside it.

    Mirrors upstream OmniParser ``remove_overlap_new`` (keep the smaller
    box; containment = intersection / area of the smaller box). Inputs are
    element dicts with a ``bbox_xyxy`` key; order is preserved.
    """
    kept: list[dict[str, Any]] = []
    for element in elements:
        box = [float(v) for v in element["bbox_xyxy"]]
        area = _box_area(box)
        drop = False
        for other in elements:
            if other is element:
                continue
            other_box = [float(v) for v in other["bbox_xyxy"]]
            other_area = _box_area(other_box)
            if other_area >= area or other_area <= 0:
                continue
            if _intersection_area(box, other_box) / other_area >= containment_threshold:
                drop = True
                break
        if not drop:
            kept.append(element)
    return kept


def decode_image_b64(image_b64: str) -> Any:
    """Decode raw base64 or a ``data:`` URL into a PIL RGB image.

    Raises ``ValueError`` for empty/invalid payloads so tool handlers can
    report ``available: false`` instead of crashing.
    """
    from PIL import Image  # noqa: PLC0415 - Pillow is a vision dependency

    if not image_b64 or not isinstance(image_b64, str):
        raise ValueError("empty image payload")
    text = image_b64.strip()
    if text.startswith("data:"):
        _, _, encoded = text.partition(",")
        if not encoded:
            raise ValueError("empty data URL payload")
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
    try:
        with Image.open(io.BytesIO(raw)) as img:
            return img.convert("RGB").copy()
    except Exception as exc:  # noqa: BLE001 - surfaced as invalid image
        raise ValueError(f"could not decode image bytes: {exc}") from exc


def crop_for_caption(image: Any, bbox_xyxy: list[float], size: int = _CAPTION_CROP_SIZE) -> Any:
    """Crop ``bbox_xyxy`` from a PIL image and resize to ``size``x``size``.

    Coordinates are clipped to the image; a degenerate/empty crop yields a
    blank ``size``x``size`` image instead of raising.
    """
    from PIL import Image  # noqa: PLC0415

    width, height = image.size
    x1 = int(min(max(float(bbox_xyxy[0]), 0), width))
    y1 = int(min(max(float(bbox_xyxy[1]), 0), height))
    x2 = int(min(max(float(bbox_xyxy[2]), 0), width))
    y2 = int(min(max(float(bbox_xyxy[3]), 0), height))
    if x2 <= x1 or y2 <= y1:
        return Image.new("RGB", (size, size), color=(255, 255, 255))
    return image.crop((x1, y1, x2, y2)).resize((size, size))


def _clip_box(box: Any, width: int, height: int) -> list[float] | None:
    try:
        x1, y1, x2, y2 = (float(v) for v in box)
    except (TypeError, ValueError):
        return None
    x1 = min(max(x1, 0.0), float(width))
    y1 = min(max(y1, 0.0), float(height))
    x2 = min(max(x2, 0.0), float(width))
    y2 = min(max(y2, 0.0), float(height))
    if x2 <= x1 or y2 <= y1:
        return None
    return [round(x1, 2), round(y1, 2), round(x2, 2), round(y2, 2)]


def caption_checkpoint_info(caption_dir: Path) -> dict[str, Any]:
    """Classify a Florence caption checkpoint directory by its ``config.json``.

    The official OmniParser ``icon_caption`` checkpoint is a remote-code
    checkpoint (``auto_map`` present, ``text_config.model_type`` is
    ``"florence2_language"``). Native ``transformers`` Florence-2 cannot
    load it faithfully (see ``_load_captioner_sync``), so the plugin refuses
    such checkpoints loudly rather than risking silently mismatched weights.
    """
    config_path = Path(caption_dir) / "config.json"
    if not config_path.is_file():
        return {"remote_code": None, "detail": "no config.json in caption dir"}
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - reported, not raised
        return {"remote_code": None, "detail": "caption config.json is unreadable"}
    text_type = (config.get("text_config") or {}).get("model_type")
    remote = bool(config.get("auto_map")) or text_type == "florence2_language"
    return {
        "remote_code": remote,
        "detail": (
            f"text_config.model_type={text_type!r}, "
            f"auto_map={'present' if config.get('auto_map') else 'absent'}"
        ),
    }


def _file_info(path: Path) -> dict[str, Any]:
    exists = path.is_file()
    return {
        "path": str(path),
        "exists": exists,
        "size_bytes": path.stat().st_size if exists else None,
    }


def discover_detectors(
    weights_dir: Path | None = None,
    *,
    explicit_path: Path | None = None,
) -> dict[str, Any]:
    """Discover installed OmniParser detectors in strict priority order.

    Order: ``icon_detect_v3`` -> ``icon_detect_v2`` -> ``icon_detect/model.pt``.
    Never touches the network or downloads weights. When ``explicit_path`` is
    given, that exact path is reported instead of falling back to defaults.
    """
    base_dir = Path(weights_dir) if weights_dir is not None else DEFAULT_WEIGHTS_DIR
    available: list[dict[str, Any]] = []
    missing_optional: list[dict[str, Any]] = []

    if explicit_path is not None:
        exp = Path(explicit_path)
        info = _file_info(exp)
        backend = "torchscript" if "icon_detect_v3" in exp.parts else "ultralytics"
        det_id = (
            "icon_detect_v3"
            if "icon_detect_v3" in exp.parts
            else "icon_detect_v2"
            if "icon_detect_v2" in exp.parts
            else "icon_detect"
            if exp.parent.name == "icon_detect"
            else "custom"
        )
        license_name = "MIT" if det_id == "icon_detect_v3" else "AGPL-3.0"
        if info["exists"]:
            entry = {
                "id": det_id,
                **info,
                "backend": backend,
                "repo_id": SOURCE_REPO,
                "license": license_name,
                "explicit": True,
            }
            available.append(entry)
            active: dict[str, Any] | None = entry
        else:
            active = None
        return {
            "weights_dir": str(base_dir),
            "active": active,
            "active_detector": active["id"] if active else None,
            "available_detectors": available,
            "missing_optional": missing_optional,
        }

    for spec in DETECTOR_CANDIDATES:
        candidate = base_dir / spec["relative_path"]
        info = _file_info(candidate)
        if info["exists"]:
            available.append(
                {
                    "id": spec["id"],
                    **info,
                    "backend": spec["backend"],
                    "repo_id": spec["repo_id"],
                    "license": spec["license"],
                    "optional": spec["optional"],
                    "note": spec["note"],
                }
            )
        elif spec["optional"]:
            missing_optional.append(
                {
                    "id": spec["id"],
                    "expected_path": str(candidate),
                    "repo_id": spec["repo_id"],
                    "license": spec["license"],
                    "reason": f"optional detector weights not found at {candidate}",
                }
            )

    active = available[0] if available else None
    return {
        "weights_dir": str(base_dir),
        "active": active,
        "active_detector": active["id"] if active else None,
        "available_detectors": available,
        "missing_optional": missing_optional,
    }


# ─────────────────────────────────────────────────────────────────────────────
# Plugin
# ─────────────────────────────────────────────────────────────────────────────


class OmniParserPlugin(JarvisPlugin):
    """OmniParser v2 GUI grounding exposed as ``omniparser.*`` tools."""

    name = "vision_omniparser"
    version = "1.0.0"
    capabilities = ("vision", "gui_grounding")

    def __init__(
        self,
        detector_fn: DetectorFn | None = None,
        caption_fn: CaptionFn | None = None,
    ) -> None:
        #: Test seams. When set, they replace the real Ultralytics detector /
        #: Florence captioner; results are labelled with their source so a
        #: fake can never pass as a real model run.
        self.detector_fn = detector_fn
        self.caption_fn = caption_fn

        self.weights_dir = DEFAULT_WEIGHTS_DIR
        self.detector_path = DEFAULT_DETECTOR_PATH
        self._explicit_detector_path = False
        self.caption_dir = DEFAULT_CAPTION_DIR
        self.device = "cpu"
        self.confidence_threshold = _DEFAULT_CONFIDENCE
        self.iou_threshold = _DEFAULT_IOU
        self.caption_batch_size = _DEFAULT_CAPTION_BATCH_SIZE
        self.enabled = False

        self._model: Any = None
        self._active_detector_info: dict[str, Any] | None = None
        self._fallback_reason: str | None = None
        self._caption_model: Any = None
        self._caption_processor: Any = None
        self.error: str | None = None
        self.caption_error: str | None = None
        self._load_lock: asyncio.Lock | None = None
        self._caption_load_lock: asyncio.Lock | None = None
        self._ctx: PluginContext | None = None

    # ── lifecycle ──────────────────────────────────────────────────────

    async def setup(self, context: PluginContext) -> None:
        self._ctx = context
        self._load_lock = asyncio.Lock()
        self._caption_load_lock = asyncio.Lock()
        settings = context.settings or {}
        cfg = settings.get("vision_omniparser") or settings.get("omniparser") or {}
        if not isinstance(cfg, dict):
            cfg = {}

        raw_weights_dir = cfg.get("weights_dir")
        if raw_weights_dir:
            self.weights_dir = Path(str(raw_weights_dir))
        raw_detector = cfg.get("model_path") or cfg.get("detector_path") or cfg.get("path")
        if raw_detector:
            candidate = Path(str(raw_detector))
            self.detector_path = (
                candidate
                if candidate.is_absolute() or candidate.exists()
                else self.weights_dir / candidate.name
                if candidate.suffix == ".pt"
                else candidate
            )
            self._explicit_detector_path = True
        else:
            self._explicit_detector_path = False
            discovered = discover_detectors(self.weights_dir)
            if discovered["active"] is not None:
                self.detector_path = Path(discovered["active"]["path"])
            else:
                self.detector_path = self.weights_dir / DETECTOR_RELATIVE_PATH
        raw_caption = cfg.get("caption_path") or cfg.get("caption_dir")
        if raw_caption:
            candidate = Path(str(raw_caption))
            self.caption_dir = (
                candidate
                if candidate.is_absolute() or candidate.exists()
                else DEFAULT_WEIGHTS_DIR / candidate
            )
        self.device = str(cfg.get("device", "cpu"))
        self.confidence_threshold = float(
            cfg.get("confidence_threshold", cfg.get("confidence", _DEFAULT_CONFIDENCE))
        )
        self.iou_threshold = float(cfg.get("iou_threshold", cfg.get("iou", _DEFAULT_IOU)))
        self.caption_batch_size = max(
            1, int(cfg.get("caption_batch_size", _DEFAULT_CAPTION_BATCH_SIZE))
        )
        self.enabled = bool(cfg.get("enabled", False))
        logger.info(
            "OmniParser plugin ready: detector=%s caption_dir=%s device=%s (lazy)",
            self.detector_path,
            self.caption_dir,
            self.device,
        )

    async def teardown(self) -> None:
        self._model = None
        self._caption_model = None
        self._caption_processor = None

    # ── status ─────────────────────────────────────────────────────────

    def _caption_weights_info(self) -> dict[str, Any]:
        weights = self.caption_dir / CAPTION_WEIGHTS_FILENAME
        info = _file_info(weights)
        processor_files = {
            name: (self.caption_dir / name).is_file() for name in CAPTION_PROCESSOR_FILES
        }
        return {
            "path": str(self.caption_dir),
            "weights": info,
            "expected_size_bytes": EXPECTED_CAPTION_SIZE,
            "checkpoint": caption_checkpoint_info(Path(self.caption_dir)),
            "processor_files": processor_files,
            "processor_files_present": all(processor_files.values()),
        }

    def _current_discovery(self) -> dict[str, Any]:
        explicit = (
            Path(self.detector_path)
            if (self._explicit_detector_path or Path(self.detector_path) != (Path(self.weights_dir) / DETECTOR_RELATIVE_PATH))
            else None
        )
        if explicit is not None:
            # If setup() auto-selected icon_detect_v3/v2 from weights_dir, still
            # report full ordered discovery across weights_dir.
            if not self._explicit_detector_path:
                try:
                    explicit.relative_to(Path(self.weights_dir))
                    return discover_detectors(self.weights_dir)
                except ValueError:
                    pass
        return discover_detectors(self.weights_dir, explicit_path=explicit)

    def model_status(self) -> dict[str, Any]:
        """JSON-safe snapshot; never loads a model or touches the network."""
        discovery = self._current_discovery()
        active_info = self._active_detector_info or discovery["active"]
        detector_path = Path(active_info["path"]) if active_info else Path(self.detector_path)
        detector = _file_info(detector_path)
        caption = self._caption_weights_info()
        import importlib.util

        active_id = (
            "injected_detector_fn"
            if self.detector_fn is not None
            else (active_info["id"] if active_info else None)
        )
        active_backend = (
            "injected_detector_fn"
            if self.detector_fn is not None
            else (active_info["backend"] if active_info else "ultralytics")
        )
        return {
            "plugin": self.name,
            "model": f"{SOURCE_REPO} {active_id or 'icon_detect/model.pt'} ({active_backend})",
            "source_repo": SOURCE_REPO,
            "enabled": self.enabled,
            "device": self.device,
            "active_detector": active_id,
            "available_detectors": discovery["available_detectors"],
            "missing_optional": discovery["missing_optional"],
            "fallback_reason": self._fallback_reason,
            "detector": {
                **detector,
                "id": active_id,
                "license": active_info.get("license") if active_info else None,
                "expected_size_bytes": EXPECTED_DETECTOR_SIZE,
                "expected_sha256": EXPECTED_DETECTOR_SHA256,
                "loaded": self._model is not None or self.detector_fn is not None,
                "backend": active_backend,
                "class_name": "icon",
                "error": self.error,
            },
            "captioner": {
                **caption,
                "weights_exists": caption["weights"]["exists"],
                "weights_size_bytes": caption["weights"]["size_bytes"],
                "available": bool(caption["weights"]["exists"])
                and caption["processor_files_present"],
                "loaded": self._caption_model is not None or self.caption_fn is not None,
                "backend": (
                    "transformers-florence2" if self.caption_fn is None else "injected_caption_fn"
                ),
                "processor_repo": CAPTION_PROCESSOR_REPO,
                "transformers_installed": importlib.util.find_spec("transformers") is not None,
                "error": self.caption_error,
            },
            "confidence_threshold": self.confidence_threshold,
            "iou_threshold": self.iou_threshold,
            "ocr": {
                "available": False,
                "note": (
                    "Upstream EasyOCR/PaddleOCR stage is not wired in this plugin; "
                    "element text comes only from Florence captions when available."
                ),
            },
            "error": self.error,
        }

    # ── detector (lazy, real TorchScript/Ultralytics load or injected seam) ──

    def _load_detector_sync(self, candidate: dict[str, Any] | None = None) -> Any:
        target_path = Path(candidate["path"]) if candidate else Path(self.detector_path)
        backend = candidate["backend"] if candidate else "ultralytics"
        if backend == "torchscript":
            import torch  # noqa: PLC0415 - optional dependency

            map_loc = "cpu" if self.device in {"", "auto", "cpu"} else self.device
            model = torch.jit.load(str(target_path), map_location=map_loc)
            model.eval()
            return model

        from ultralytics import YOLO  # noqa: PLC0415 - optional dependency

        model = YOLO(str(target_path))
        if self.device and self.device != "auto":
            try:
                model.to(self.device)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Could not move detector to %s: %s", self.device, exc)
        return model

    async def _ensure_detector(self) -> bool:
        """Load the highest-priority available detector on first use.

        Never raises; sets ``self.error`` and falls back cleanly from
        ``icon_detect_v3`` -> ``icon_detect_v2`` -> ``icon_detect`` when a
        higher-priority optional checkpoint fails to load.
        """
        if self.detector_fn is not None or self._model is not None:
            return True
        if self._load_lock is None:
            self._load_lock = asyncio.Lock()
        async with self._load_lock:
            if self._model is not None:
                return True
            import importlib.util

            discovery = self._current_discovery()
            candidates = list(discovery["available_detectors"])
            if not candidates:
                self._active_detector_info = None
                self.error = (
                    f"detector weights not found at {self.detector_path}; download "
                    f"{SOURCE_REPO}:icon_detect_v3/model.pt (MIT) or "
                    f"{SOURCE_REPO}:icon_detect/model.pt there "
                    f"(expected {EXPECTED_DETECTOR_SIZE} bytes, sha256 "
                    f"{EXPECTED_DETECTOR_SHA256})"
                )
                return False

            loop = asyncio.get_running_loop()
            errors: list[str] = []
            for idx, candidate in enumerate(candidates):
                backend = candidate.get("backend", "ultralytics")
                if backend == "torchscript" and importlib.util.find_spec("torch") is None:
                    errors.append(f"{candidate['id']}: torch is not installed")
                    continue
                if backend == "ultralytics" and importlib.util.find_spec("ultralytics") is None:
                    errors.append(f"{candidate['id']}: ultralytics is not installed")
                    continue
                try:
                    self._model = await loop.run_in_executor(None, self._load_detector_sync, candidate)
                    self._active_detector_info = candidate
                    self.detector_path = Path(candidate["path"])
                    self._fallback_reason = "; ".join(errors) if idx > 0 and errors else None
                    self.error = None
                    logger.info(
                        "OmniParser detector loaded: id=%s backend=%s path=%s",
                        candidate["id"],
                        backend,
                        candidate["path"],
                    )
                    return True
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{candidate['id']}: {exc}")
                    logger.warning("OmniParser detector %s unavailable: %s", candidate["id"], exc)

            self._model = None
            self._active_detector_info = None
            self.error = f"detector load failed: {'; '.join(errors)}"
            return False

    def _detect_sync(self, image: Any, confidence: float, iou: float) -> list[dict[str, Any]]:
        """Run the detector (real model or injected seam) in an executor."""
        if self.detector_fn is not None:
            return list(self.detector_fn(image, confidence, iou))
        active_backend = (self._active_detector_info or {}).get("backend", "ultralytics")
        if active_backend == "torchscript":
            return self._detect_torchscript_sync(image, confidence, iou)
        width, height = image.size
        results = self._model.predict(
            source=image,
            conf=confidence,
            iou=iou,
            imgsz=[height, width],  # upstream passes native (h, w)
            verbose=False,
        )
        if not results:
            return []
        boxes = results[0].boxes
        if boxes is None or len(boxes) == 0:
            return []
        names = getattr(self._model, "names", {}) or {}
        elements: list[dict[str, Any]] = []
        for box in boxes:
            class_id = int(box.cls[0].item())
            elements.append(
                {
                    "bbox_xyxy": [float(v) for v in box.xyxy[0].tolist()],
                    "confidence": float(box.conf[0].item()),
                    "class_name": str(names.get(class_id, class_id))
                    if isinstance(names, dict)
                    else str(class_id),
                }
            )
        return elements

    def _detect_torchscript_sync(
        self, image: Any, confidence: float, iou: float
    ) -> list[dict[str, Any]]:
        """Run MIT-licensed YOLOv9-E TorchScript detector (``icon_detect_v3``)."""
        import numpy as np  # noqa: PLC0415
        import torch  # noqa: PLC0415
        from torchvision.ops import nms  # noqa: PLC0415

        orig_w, orig_h = image.size
        imgsz = 1280
        scale = min(imgsz / max(orig_w, 1), imgsz / max(orig_h, 1))
        new_w = max(1, int(round(orig_w * scale)))
        new_h = max(1, int(round(orig_h * scale)))
        pad_x = (imgsz - new_w) // 2
        pad_y = (imgsz - new_h) // 2

        from PIL import Image  # noqa: PLC0415

        canvas = Image.new("RGB", (imgsz, imgsz), (114, 114, 114))
        canvas.paste(image.resize((new_w, new_h)), (pad_x, pad_y))
        arr = np.asarray(canvas, dtype=np.float32) / 255.0
        tensor = torch.from_numpy(arr).permute(2, 0, 1).unsqueeze(0)
        map_loc = "cpu" if self.device in {"", "auto", "cpu"} else self.device
        tensor = tensor.to(map_loc)

        with torch.no_grad():
            raw_out = self._model(tensor)
        if isinstance(raw_out, (tuple, list)):
            raw_out = raw_out[0]
        if not isinstance(raw_out, torch.Tensor) or raw_out.ndim != 3:
            raise RuntimeError(f"unexpected TorchScript output shape: {type(raw_out)}")

        preds = raw_out[0]
        # Handle either (N, 4+C) or (4+C, N) YOLOv9 output layouts.
        if preds.shape[0] < preds.shape[1] and preds.shape[0] <= 128:
            preds = preds.transpose(0, 1)
        if preds.shape[1] < 5:
            return []

        xywh = preds[:, :4]
        scores = preds[:, 4:].max(dim=1).values
        mask = scores >= float(confidence)
        if not bool(mask.any()):
            return []
        xywh = xywh[mask]
        scores = scores[mask]

        x1 = (xywh[:, 0] - xywh[:, 2] * 0.5 - pad_x) / scale
        y1 = (xywh[:, 1] - xywh[:, 3] * 0.5 - pad_y) / scale
        x2 = (xywh[:, 0] + xywh[:, 2] * 0.5 - pad_x) / scale
        y2 = (xywh[:, 1] + xywh[:, 3] * 0.5 - pad_y) / scale
        boxes = torch.stack([x1, y1, x2, y2], dim=1)
        keep = nms(boxes, scores, float(iou))

        elements: list[dict[str, Any]] = []
        for idx in keep.tolist():
            elements.append(
                {
                    "bbox_xyxy": [float(v) for v in boxes[idx].tolist()],
                    "confidence": float(scores[idx].item()),
                    "class_name": "icon",
                }
            )
        return elements

    # ── captioner (lazy, real Florence-2 or injected seam) ─────────────

    async def _ensure_captioner(self) -> bool:
        """Load Florence-2 on first use. Never raises; sets caption_error."""
        if self.caption_fn is not None or self._caption_model is not None:
            return True
        if self._caption_load_lock is None:
            self._caption_load_lock = asyncio.Lock()
        async with self._caption_load_lock:
            if self._caption_model is not None:
                return True
            try:
                import importlib.util

                if importlib.util.find_spec("transformers") is None:
                    self.caption_error = "transformers is not installed"
                    return False
                weights = self.caption_dir / CAPTION_WEIGHTS_FILENAME
                if not weights.is_file():
                    self.caption_error = (
                        f"caption weights not found at {weights}; download "
                        f"{SOURCE_REPO}:icon_caption/{{config.json,"
                        f"generation_config.json,{CAPTION_WEIGHTS_FILENAME}}} plus "
                        f"processor files from {CAPTION_PROCESSOR_REPO} into "
                        f"{self.caption_dir} (expected {EXPECTED_CAPTION_SIZE} bytes)"
                    )
                    return False
                missing = [
                    name
                    for name in CAPTION_PROCESSOR_FILES
                    if not (self.caption_dir / name).is_file()
                ]
                if missing:
                    self.caption_error = (
                        f"caption processor files missing in {self.caption_dir}: "
                        f"{', '.join(missing)} (from {CAPTION_PROCESSOR_REPO})"
                    )
                    return False
                loop = asyncio.get_running_loop()
                model, processor = await loop.run_in_executor(None, self._load_captioner_sync)
                self._caption_model = model
                self._caption_processor = processor
                self.caption_error = None
                logger.info("OmniParser Florence captioner loaded: %s", self.caption_dir)
                return True
            except Exception as exc:  # noqa: BLE001
                self.caption_error = f"captioner load failed: {exc}"
                self._caption_model = None
                self._caption_processor = None
                logger.warning("OmniParser captioner unavailable: %s", exc)
                return False

    def _load_captioner_sync(self) -> tuple[Any, Any]:
        # Guard: the official OmniParser Florence checkpoint is a
        # remote-code checkpoint. With transformers 5.27.1 (this repo's venv)
        # every loading route fails or would silently mismatch weights:
        # native processor -> "TokenizersBackend has no attribute
        # image_token"; native model -> config rejects text_config
        # model_type "florence2_language" and checkpoint keys
        # (language_model.model.*) don't match the native module tree
        # (model.language_model.*); upstream remote code ->
        # AttributeError: 'Florence2LanguageConfig' object has no attribute
        # 'forced_bos_token_id'. Refuse loudly instead of fabricating
        # captions from mismatched/random weights.
        checkpoint = caption_checkpoint_info(Path(self.caption_dir))
        if checkpoint["remote_code"]:
            raise RuntimeError(
                "OmniParser Florence caption checkpoint is a remote-code "
                f"checkpoint ({checkpoint['detail']}); native transformers "
                "loading is incompatible (see plugin README) and would "
                "silently mismatch weights, so captions are unavailable"
            )
        import torch  # noqa: PLC0415
        from transformers import AutoProcessor  # noqa: PLC0415

        processor = AutoProcessor.from_pretrained(
            str(self.caption_dir),
            local_files_only=True,
            trust_remote_code=False,
        )
        try:
            from transformers import Florence2ForConditionalGeneration  # noqa: PLC0415

            model = Florence2ForConditionalGeneration.from_pretrained(
                str(self.caption_dir),
                torch_dtype=torch.float32,
                local_files_only=True,
                trust_remote_code=False,
            )
        except ImportError:
            from transformers import AutoModelForCausalLM  # noqa: PLC0415

            model = AutoModelForCausalLM.from_pretrained(
                str(self.caption_dir),
                torch_dtype=torch.float32,
                local_files_only=True,
                trust_remote_code=False,
            )
        if self.device and self.device != "auto":
            model = model.to(self.device)
        model.eval()
        return model, processor

    def _caption_sync(self, crops: list[Any]) -> list[str]:
        """Caption crops with the real Florence-2 model (executor thread)."""
        if self.caption_fn is not None:
            return [str(c) for c in self.caption_fn(crops)]
        import torch  # noqa: PLC0415

        model, processor = self._caption_model, self._caption_processor
        captions: list[str] = []
        for start in range(0, len(crops), self.caption_batch_size):
            batch = crops[start : start + self.caption_batch_size]
            inputs = processor(
                text=[_CAPTION_PROMPT] * len(batch),
                images=batch,
                return_tensors="pt",
                padding=True,
            )
            kwargs: dict[str, Any] = {}
            for key in ("input_ids", "pixel_values", "attention_mask"):
                if key in inputs:
                    value = inputs[key]
                    kwargs[key] = value.to(self.device) if hasattr(value, "to") else value
            with torch.no_grad():
                generated = model.generate(
                    **kwargs,
                    max_new_tokens=20,
                    num_beams=1,
                    do_sample=False,
                )
            raw_texts = processor.batch_decode(generated, skip_special_tokens=False)
            for text in raw_texts:
                captions.append(self._clean_caption(text, processor))
        return captions

    @staticmethod
    def _clean_caption(text: str, processor: Any) -> str:
        post = getattr(processor, "post_process_generation", None)
        if callable(post):
            try:
                cleaned = post(text, task=_CAPTION_PROMPT, image_size=(_CAPTION_CROP_SIZE,) * 2)
                if isinstance(cleaned, dict):  # transformers>=5 returns {task: text}
                    cleaned = cleaned.get(_CAPTION_PROMPT, "")
                if isinstance(cleaned, str) and cleaned.strip():
                    return cleaned.strip()
            except Exception:  # noqa: BLE001 - fall back to manual cleanup
                pass
        cleaned = text.replace(_CAPTION_PROMPT, " ")
        cleaned = re.sub(r"<[^>]+>", " ", cleaned)
        return " ".join(cleaned.split()).strip()

    # ── grounding core ─────────────────────────────────────────────────

    async def ground(
        self,
        image_b64: str,
        query: str | None = None,
        confidence: float | None = None,
        iou: float | None = None,
        use_captioner: bool = True,
    ) -> dict[str, Any]:
        """Detect GUI elements, optionally caption them, rank for ``query``."""
        started = time.perf_counter()
        caption_info = self._caption_weights_info()
        caption_state: dict[str, Any] = {
            "available": bool(caption_info["weights"]["exists"])
            and caption_info["processor_files_present"],
            "loaded": self._caption_model is not None or self.caption_fn is not None,
            "used": False,
            "weights_path": caption_info["weights"]["path"],
            "weights_exists": caption_info["weights"]["exists"],
            "weights_size_bytes": caption_info["weights"]["size_bytes"],
            "expected_size_bytes": EXPECTED_CAPTION_SIZE,
            "error": None,
            "note": None,
        }
        discovery = self._current_discovery()
        base: dict[str, Any] = {
            "available": False,
            "error": None,
            "plugin": self.name,
            "model": f"{SOURCE_REPO} icon_detect/model.pt (Ultralytics YOLO)",
            "active_detector": (
                "injected_detector_fn" if self.detector_fn is not None else discovery["active_detector"]
            ),
            "available_detectors": discovery["available_detectors"],
            "missing_optional": discovery["missing_optional"],
            "fallback_reason": self._fallback_reason,
            "captioner": caption_state,
            "elements": [],
            "count": 0,
            "best_match": None,
            "matches": [],
            "ranking": {"method": "unavailable", "description": ""},
        }
        try:
            image = decode_image_b64(image_b64)
        except Exception as exc:  # noqa: BLE001
            base["error"] = f"invalid image: {exc}"
            base["ranking"] = {"method": "unavailable", "description": "invalid image"}
            return base
        width, height = image.size
        base["image_width"] = int(width)
        base["image_height"] = int(height)
        base["query"] = query

        if not await self._ensure_detector():
            base["error"] = self.error or "detector unavailable"
            base["ranking"] = {
                "method": "unavailable",
                "description": "detector weights/model unavailable; no boxes were produced",
            }
            return base
        if self._active_detector_info is not None and self.detector_fn is None:
            base["active_detector"] = self._active_detector_info["id"]
            base["fallback_reason"] = self._fallback_reason
            base["model"] = (
                f"{SOURCE_REPO} {self._active_detector_info['id']} "
                f"({self._active_detector_info['backend']})"
            )

        conf = float(confidence if confidence is not None else self.confidence_threshold)
        iou_thr = float(iou if iou is not None else self.iou_threshold)
        loop = asyncio.get_running_loop()
        try:
            raw = await loop.run_in_executor(None, self._detect_sync, image, conf, iou_thr)
        except Exception as exc:  # noqa: BLE001
            logger.exception("OmniParser detector inference failed")
            base["error"] = f"detector inference failed: {exc}"
            base["ranking"] = {
                "method": "unavailable",
                "description": "detector inference crashed; no boxes were produced",
            }
            return base

        elements: list[dict[str, Any]] = []
        for item in raw:
            clipped = _clip_box(item.get("bbox_xyxy"), width, height)
            if clipped is None:
                continue
            elements.append(
                {
                    "bbox_xyxy": clipped,
                    "center_xy": [
                        round((clipped[0] + clipped[2]) / 2.0, 2),
                        round((clipped[1] + clipped[3]) / 2.0, 2),
                    ],
                    "confidence": float(item.get("confidence", 0.0)),
                    "class_name": str(item.get("class_name", "icon")),
                    "caption": "",
                    "caption_source": "unavailable",
                    "query_score": None,
                }
            )
        elements = filter_contained_boxes(elements)

        # Captions: real Florence-2 (or injected seam) when requested and
        # loadable; otherwise empty captions with an explicit note.
        if elements and use_captioner:
            caption_state["loaded"] = self._caption_model is not None or self.caption_fn is not None
            if await self._ensure_captioner():
                try:
                    crops = [crop_for_caption(image, el["bbox_xyxy"]) for el in elements]
                    captions = await loop.run_in_executor(None, self._caption_sync, crops)
                    source = "injected_caption_fn" if self.caption_fn is not None else "florence2"
                    for element, caption in zip(elements, captions, strict=False):
                        element["caption"] = str(caption)
                        element["caption_source"] = source
                except Exception as exc:  # noqa: BLE001
                    self.caption_error = f"captioner inference failed: {exc}"
                    logger.warning("OmniParser captioning failed: %s", exc)
                    caption_state["error"] = self.caption_error
                    caption_state["note"] = "captioner inference failed; captions left empty"
                else:
                    caption_state["used"] = True
                    caption_state["loaded"] = True
                    if self.caption_fn is not None:
                        caption_state["available"] = True
            if not caption_state["used"]:
                caption_state["error"] = caption_state["error"] or self.caption_error
                caption_state["note"] = (
                    "captioner unavailable; returning detected boxes with empty "
                    "captions (no captions were fabricated)"
                )
        elif elements and not use_captioner:
            caption_state["note"] = "captioner disabled by caller (use_captioner=False)"
        elif not elements:
            caption_state["note"] = "no elements detected; captioner not run"

        # Ranking. With a query, score by caption token overlap; elements
        # then sort by (score, detector confidence). Without captions every
        # score is 0, so we fall back to detector confidence and claim no
        # match (best_match stays None).
        has_captions = any(el["caption"] for el in elements)
        if query:
            for element in elements:
                element["query_score"] = round(query_score(element["caption"], query), 4)
            elements.sort(key=lambda el: (-(el["query_score"] or 0.0), -el["confidence"]))
            if has_captions:
                method, description = (
                    "caption_token_overlap",
                    "ranked by fraction of distinct query tokens present in the "
                    "Florence caption (lexical overlap, not semantic matching); "
                    "ties broken by detector confidence",
                )
            else:
                method, description = (
                    "detector_confidence_only_no_caption_signal",
                    "query given but no captions available, so no element could "
                    "be matched to the query; order is detector confidence only",
                )
        else:
            elements.sort(key=lambda el: -el["confidence"])
            method, description = (
                "detector_confidence",
                "no query given; elements ordered by detector confidence",
            )

        for index, element in enumerate(elements):
            element["id"] = index
        matches = [el for el in elements if el["query_score"] is not None and el["query_score"] > 0]
        best_match = matches[0] if matches else None

        base.update(
            {
                "available": True,
                "error": None,
                "elements": elements,
                "count": len(elements),
                "best_match": best_match,
                "matches": matches,
                "ranking": {"method": method, "description": description},
                "inference_ms": round((time.perf_counter() - started) * 1000.0, 1),
            }
        )
        await self._publish_grounding(base)
        return base

    async def _publish_grounding(self, result: dict[str, Any]) -> None:
        events = getattr(self._ctx, "events", None) if self._ctx else None
        if events is None or not result.get("available"):
            return
        try:
            await events.publish(
                "omniparser.grounding",
                {
                    "count": result["count"],
                    "query": result.get("query"),
                    "best_match_id": (result.get("best_match") or {}).get("id"),
                    "model": result["model"],
                },
                source=self.name,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Failed to publish omniparser.grounding: %s", exc)

    # ── tools ──────────────────────────────────────────────────────────

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name="omniparser.ground",
                description=(
                    "Ground a GUI element in a base64 screenshot: run the "
                    "OmniParser v2 icon detector, optionally caption each "
                    "element with Florence-2, and (when query is given) rank "
                    "elements by caption/query token overlap. Returns boxes "
                    "with captions; captions are empty (and labelled "
                    "unavailable) when the captioner weights are absent."
                ),
                handler=self._tool_ground,
                parameters={
                    "type": "object",
                    "properties": {
                        "image_b64": {
                            "type": "string",
                            "description": "Base64-encoded JPEG/PNG screenshot",
                        },
                        "query": {
                            "type": "string",
                            "description": "Element to find, e.g. 'search button'",
                        },
                        "confidence": {
                            "type": "number",
                            "description": "Detector confidence threshold 0..1",
                        },
                        "iou": {
                            "type": "number",
                            "description": "Detector NMS IoU threshold 0..1",
                        },
                        "use_captioner": {
                            "type": "boolean",
                            "description": "Run Florence-2 captions (default true)",
                        },
                    },
                    "required": ["image_b64"],
                },
                safety="safe",
                category="vision",
            ),
            ToolSpec(
                name="omniparser.status",
                description=(
                    "Report OmniParser detector/captioner weights, load state and configuration."
                ),
                handler=self._tool_status,
                parameters={"type": "object", "properties": {}, "required": []},
                safety="safe",
                category="vision",
            ),
        ]

    async def _tool_ground(
        self,
        image_b64: str,
        query: str | None = None,
        confidence: float | None = None,
        iou: float | None = None,
        use_captioner: bool = True,
    ) -> dict[str, Any]:
        return await self.ground(
            image_b64,
            query=query,
            confidence=confidence,
            iou=iou,
            use_captioner=use_captioner,
        )

    async def _tool_status(self) -> dict[str, Any]:
        return self.model_status()


# Export the plugin class for discovery
Plugin = OmniParserPlugin

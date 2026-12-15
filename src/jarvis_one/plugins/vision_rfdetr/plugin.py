"""
RF-DETR Vision Plugin — object detection via ONNX Runtime.

Runs an exported RF-DETR model (``rf-detr-nano.onnx`` by default, 384x384
input) directly with ONNX Runtime: no ``rfdetr``/``torch`` import at
inference time. The ``.onnx`` artifact is produced offline from the official
Roboflow COCO checkpoint (see ``README.md`` in this directory); when it is
missing the plugin degrades gracefully and reports where it looked, instead
of crashing the kernel — the same contract as ``vision_yolo``.

Pre/post-processing mirrors upstream RF-DETR's exported-model runtime
(ImageNet-normalised NCHW input, per-class sigmoid, top-``num_select``
query/class pairs, normalised ``cxcywh`` -> pixel ``xyxy``), and raw outputs
are matched by tensor name (``dets`` = boxes, ``labels`` = logits).
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import time
from pathlib import Path
from typing import Any

import numpy as np

from jarvis_one.platform.paths import MODELS_DIR
from jarvis_one.platform.plugin import PluginContext, ToolSpec
from jarvis_one.platform.vision import COCO_CLASSES, BoundingBox, DetectionResult
from jarvis_one.platform.vision_providers import VisionProvider

logger = logging.getLogger("jarvis_one.plugins.vision_rfdetr")

_WEIGHTS_DIR = MODELS_DIR / "vision"
_DEFAULT_MODEL_NAME = "rf-detr-nano"
_DEFAULT_ONNX_FILENAME = "rf-detr-nano.onnx"
_DEFAULT_INPUT_SIZE = 384  # RF-DETR Nano export resolution (Small: 512)
_DEFAULT_CONFIDENCE = 0.3
_DEFAULT_NUM_SELECT = 300

IMAGENET_MEAN = (0.485, 0.456, 0.406)
IMAGENET_STD = (0.229, 0.224, 0.225)

# Sparse COCO category-id -> name map used by the official Roboflow COCO
# checkpoints (ids 1..90 with gaps; unused slots simply never fire).
COCO_CATEGORY_NAMES: dict[int, str] = {
    1: "person",
    2: "bicycle",
    3: "car",
    4: "motorcycle",
    5: "airplane",
    6: "bus",
    7: "train",
    8: "truck",
    9: "boat",
    10: "traffic light",
    11: "fire hydrant",
    13: "stop sign",
    14: "parking meter",
    15: "bench",
    16: "bird",
    17: "cat",
    18: "dog",
    19: "horse",
    20: "sheep",
    21: "cow",
    22: "elephant",
    23: "bear",
    24: "zebra",
    25: "giraffe",
    27: "backpack",
    28: "umbrella",
    31: "handbag",
    32: "tie",
    33: "suitcase",
    34: "frisbee",
    35: "skis",
    36: "snowboard",
    37: "sports ball",
    38: "kite",
    39: "baseball bat",
    40: "baseball glove",
    41: "skateboard",
    42: "surfboard",
    43: "tennis racket",
    44: "bottle",
    46: "wine glass",
    47: "cup",
    48: "fork",
    49: "knife",
    50: "spoon",
    51: "bowl",
    52: "banana",
    53: "apple",
    54: "sandwich",
    55: "orange",
    56: "broccoli",
    57: "carrot",
    58: "hot dog",
    59: "pizza",
    60: "donut",
    61: "cake",
    62: "chair",
    63: "couch",
    64: "potted plant",
    65: "bed",
    67: "dining table",
    70: "toilet",
    72: "tv",
    73: "laptop",
    74: "mouse",
    75: "remote",
    76: "keyboard",
    77: "cell phone",
    78: "microwave",
    79: "oven",
    80: "toaster",
    81: "sink",
    82: "refrigerator",
    84: "book",
    85: "clock",
    86: "vase",
    87: "scissors",
    88: "teddy bear",
    89: "hair drier",
    90: "toothbrush",
}
_NAME_TO_COCO_INDEX = {name: i for i, name in enumerate(COCO_CLASSES)}


def _slot_to_class(slot: int, num_slots: int) -> tuple[int, str] | None:
    """Map a raw logit slot to ``(class_id, class_name)`` for reporting.

    Official COCO checkpoints expose either 91 slots (slot == COCO category
    id, slot 0 unused) or 90 slots (slot + 1 == category id); both map
    through the sparse category table and unused/gap slots return ``None``.
    An 80-wide head is treated as the contiguous platform COCO order, and any
    other width as a generic fine-tuned head (slot is the class id).
    """
    if num_slots == 91:
        name = COCO_CATEGORY_NAMES.get(slot)
    elif num_slots == 90:
        name = COCO_CATEGORY_NAMES.get(slot + 1)
    elif num_slots == 80:
        return slot, COCO_CLASSES[slot]
    else:
        return slot, str(slot)
    if name is None:
        return None
    return _NAME_TO_COCO_INDEX[name], name


def decode_detections(
    boxes_cwh: np.ndarray,
    logits: np.ndarray,
    image_width: int,
    image_height: int,
    confidence: float = _DEFAULT_CONFIDENCE,
    num_select: int = _DEFAULT_NUM_SELECT,
) -> list[BoundingBox]:
    """Decode raw RF-DETR outputs into pixel-space bounding boxes.

    ``boxes_cwh`` is ``(Q, 4)`` normalised ``cxcywh`` and ``logits`` is
    ``(Q, C)`` raw class logits for one image. RF-DETR uses independent
    per-class sigmoids (not softmax), so all ``Q * C`` query/class pairs are
    ranked together, the top ``num_select`` are kept, and pairs scoring at
    or below ``confidence`` are dropped — matching upstream
    ``PostProcess``. There is no NMS: DETR-style set prediction already
    returns one box per object.
    """
    boxes = np.asarray(boxes_cwh, dtype=np.float64)
    scores_all = np.asarray(logits, dtype=np.float64)
    if boxes.ndim != 2 or boxes.shape[1] != 4 or scores_all.ndim != 2:
        raise ValueError(
            f"expected boxes (Q,4) and logits (Q,C), got {boxes.shape} and {scores_all.shape}"
        )
    if scores_all.shape[0] != boxes.shape[0]:
        raise ValueError(
            f"query count mismatch: boxes {boxes.shape[0]} vs logits {scores_all.shape[0]}"
        )
    num_slots = scores_all.shape[1]
    flat = (1.0 / (1.0 + np.exp(-np.clip(scores_all, -88.0, 88.0)))).reshape(-1)
    if flat.size == 0:
        return []
    keep = min(int(num_select), flat.size) if num_select else flat.size
    if keep < flat.size:
        top = np.argpartition(flat, -keep)[-keep:]
        top = top[np.argsort(-flat[top], kind="stable")]
    else:
        top = np.argsort(-flat, kind="stable")
    width, height = float(image_width), float(image_height)
    scale = np.array([width, height, width, height], dtype=np.float64)
    detections: list[BoundingBox] = []
    for flat_idx in top:
        score = float(flat[flat_idx])
        if score <= confidence:
            break  # ranked descending: nothing below threshold remains
        query, slot = divmod(int(flat_idx), num_slots)
        mapped = _slot_to_class(slot, num_slots)
        if mapped is None:
            continue
        class_id, class_name = mapped
        cx, cy, bw, bh = boxes[query]
        xyxy = np.clip(
            np.array([cx - bw / 2.0, cy - bh / 2.0, cx + bw / 2.0, cy + bh / 2.0]) * scale,
            0.0,
            scale,
        )
        detections.append(
            BoundingBox(
                x1=float(xyxy[0]),
                y1=float(xyxy[1]),
                x2=float(xyxy[2]),
                y2=float(xyxy[3]),
                class_id=class_id,
                class_name=class_name,
                confidence=score,
            )
        )
    return detections


def _resize_axis_half_pixel(values: np.ndarray, out_size: int, axis: int) -> np.ndarray:
    """Bilinear resize along one axis with half-pixel centers (no antialias)."""
    in_size = values.shape[axis]
    if in_size == out_size:
        return values
    centers = (np.arange(out_size, dtype=np.float64) + 0.5) * (in_size / out_size) - 0.5
    centers = np.clip(centers, 0.0, in_size - 1.0)
    lo = np.floor(centers).astype(np.int64)
    hi = np.minimum(lo + 1, in_size - 1)
    frac = centers - lo
    moved = np.moveaxis(values, axis, -1)
    lo_vals = moved[..., lo]
    hi_vals = moved[..., hi]
    shape = [1] * (moved.ndim - 1) + [out_size]
    weights = frac.reshape(shape)
    resized = lo_vals * (1.0 - weights) + hi_vals * weights
    return np.moveaxis(resized, -1, axis)


def preprocess_rgb(rgb: np.ndarray, height: int, width: int) -> np.ndarray:
    """Resize/Normalise an ``HxWx3`` RGB uint8 image to a ``(1,3,H,W)`` float32 tensor.

    Mirrors RF-DETR inference: bilinear resize with half-pixel centers and
    no antialiasing, scale to ``[0, 1]``, then ImageNet normalisation with
    ``mean=[0.485, 0.456, 0.406]``, ``std=[0.229, 0.224, 0.225]``.
    """
    arr = np.asarray(rgb)
    if arr.ndim != 3 or arr.shape[2] != 3:
        raise ValueError(f"expected HxWx3 RGB image, got shape {arr.shape}")
    chw = arr.transpose(2, 0, 1).astype(np.float64) / 255.0
    chw = _resize_axis_half_pixel(chw, int(height), axis=1)
    chw = _resize_axis_half_pixel(chw, int(width), axis=2)
    mean = np.array(IMAGENET_MEAN, dtype=np.float64)[:, None, None]
    std = np.array(IMAGENET_STD, dtype=np.float64)[:, None, None]
    normalized = (chw - mean) / std
    return normalized[np.newaxis, :, :, :].astype(np.float32)


def _as_bgr_array(image: Any) -> np.ndarray:
    """Validate/normalise an image to a contiguous uint8 BGR array (platform contract)."""
    arr = np.asarray(image)
    if arr.ndim == 2:
        arr = np.stack([arr, arr, arr], axis=-1)
    if arr.ndim != 3 or arr.shape[2] not in (3, 4):
        raise ValueError(f"expected HxWx3 image, got shape {arr.shape}")
    if arr.shape[2] == 4:
        arr = arr[:, :, :3]
    if arr.dtype != np.uint8:
        arr = np.clip(arr, 0, 255).astype(np.uint8)
    return np.ascontiguousarray(arr)


def decode_image_b64(image_b64: str) -> np.ndarray:
    """Decode base64 JPEG/PNG bytes into a BGR numpy array."""
    raw = base64.b64decode(image_b64, validate=False)
    if not raw:
        raise ValueError("empty image payload")
    try:
        import cv2  # noqa: PLC0415 - optional dependency

        arr = np.frombuffer(raw, dtype=np.uint8)
        image = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if image is None:
            raise ValueError("could not decode image bytes")
        return image
    except ImportError:
        from PIL import Image  # noqa: PLC0415 - Pillow is a core/vision dependency

        with Image.open(io.BytesIO(raw)) as img:
            rgb = np.asarray(img.convert("RGB"), dtype=np.uint8)
        return np.ascontiguousarray(rgb[:, :, ::-1])


class RFDETRVisionPlugin(VisionProvider):
    """RF-DETR (ONNX Runtime) object detection exposed as `rfdetr.*` tools."""

    name = "vision_rfdetr"
    version = "1.0.0"
    capabilities = ("vision", "object_detection")

    def __init__(self) -> None:
        self.model_name = _DEFAULT_MODEL_NAME
        self.model_path: str | None = None
        self.device = "cpu"
        self.confidence_threshold = _DEFAULT_CONFIDENCE
        self.num_select = _DEFAULT_NUM_SELECT
        self.input_size: int | None = None
        self.enabled = False
        self.session: Any = None
        self._input_name: str | None = None
        self._input_shape: list[Any] | None = None
        self._output_names: list[str] = []
        self._providers_used: list[str] = []
        self.error: str | None = None
        self._load_lock: asyncio.Lock | None = None
        self._ctx: PluginContext | None = None

    # ── lifecycle ──────────────────────────────────────────────────────

    async def setup(self, context: PluginContext) -> None:
        self._ctx = context
        self._load_lock = asyncio.Lock()
        settings = context.settings or {}
        cfg = settings.get("vision_rfdetr") or settings.get("rfdetr") or {}
        if not isinstance(cfg, dict):
            cfg = {}
        raw_path = (
            cfg.get("model_path") or cfg.get("onnx_path") or cfg.get("path") or cfg.get("model")
        )
        if raw_path:
            candidate = Path(str(raw_path))
            if candidate.is_absolute() or candidate.exists():
                resolved = candidate
            elif candidate.suffix == ".onnx":
                resolved = _WEIGHTS_DIR / candidate.name
            else:
                resolved = candidate
            self.model_path = str(resolved)
            if candidate.suffix == ".onnx":
                self.model_name = candidate.stem
        else:
            self.model_path = str(_WEIGHTS_DIR / _DEFAULT_ONNX_FILENAME)
        self.device = str(cfg.get("device", "cpu"))
        self.confidence_threshold = float(
            cfg.get("confidence_threshold", cfg.get("confidence", _DEFAULT_CONFIDENCE))
        )
        self.num_select = int(cfg.get("num_select", cfg.get("max_detections", _DEFAULT_NUM_SELECT)))
        size_cfg = cfg.get("input_size", cfg.get("resolution"))
        self.input_size = int(size_cfg) if size_cfg else None
        self.enabled = bool(cfg.get("enabled", False))
        logger.info(
            "RF-DETR vision plugin ready: model=%s path=%s device=%s",
            self.model_name,
            self.model_path,
            self.device,
        )

    async def teardown(self) -> None:
        self.session = None

    # ── model management ───────────────────────────────────────────────

    def _resolve_model_path(self) -> str:
        if self.model_path:
            return self.model_path
        return str(_WEIGHTS_DIR / _DEFAULT_ONNX_FILENAME)

    def _load_sync(self, model_path: str) -> Any:
        import onnxruntime as ort  # noqa: PLC0415 - optional dependency (core dep)

        available = list(ort.get_available_providers())
        if self.device == "cuda":
            providers = ["CUDAExecutionProvider", "CPUExecutionProvider"]
        elif self.device == "auto":
            providers = (
                ["CUDAExecutionProvider", "CPUExecutionProvider"]
                if "CUDAExecutionProvider" in available
                else ["CPUExecutionProvider"]
            )
        else:
            providers = ["CPUExecutionProvider"]
        providers = [p for p in providers if p in available] or ["CPUExecutionProvider"]
        session = ort.InferenceSession(model_path, providers=providers)
        return session

    async def _ensure_model(self) -> None:
        """Load the ONNX session on first use. Never raises."""
        if self.session is not None:
            return
        if self._load_lock is None:
            self._load_lock = asyncio.Lock()
        async with self._load_lock:
            if self.session is not None:
                return
            try:
                import importlib.util

                if importlib.util.find_spec("onnxruntime") is None:
                    self.error = "onnxruntime is not installed; it is a core dependency (requirements/core.txt)"
                    return
                model_path = self._resolve_model_path()
                self.model_path = model_path
                if not Path(model_path).exists():
                    self.error = (
                        f"ONNX weights not found at {model_path}; export rf-detr-nano.onnx "
                        f"there (see src/jarvis_one/plugins/vision_rfdetr/README.md)"
                    )
                    return
                loop = asyncio.get_running_loop()
                session = await loop.run_in_executor(None, self._load_sync, model_path)
                inputs = session.get_inputs()
                if not inputs:
                    self.error = f"ONNX model at {model_path} has no inputs"
                    return
                self.session = session
                self._input_name = inputs[0].name
                self._input_shape = list(inputs[0].shape)
                self._output_names = [out.name for out in session.get_outputs()]
                self._providers_used = list(session.get_providers())
                self.error = None
                logger.info(
                    "RF-DETR ONNX model loaded: %s input=%s shape=%s outputs=%s",
                    model_path,
                    self._input_name,
                    self._input_shape,
                    self._output_names,
                )
            except Exception as exc:  # noqa: BLE001
                self.error = f"model load failed: {exc}"
                self.session = None
                logger.warning("RF-DETR model unavailable: %s", exc)

    def _model_input_size(self) -> tuple[int, int]:
        size = self.input_size or _DEFAULT_INPUT_SIZE
        height = width = int(size)
        if self._input_shape and len(self._input_shape) == 4:
            _, _, shape_h, shape_w = self._input_shape
            if isinstance(shape_h, int) and shape_h > 0:
                height = shape_h
            if isinstance(shape_w, int) and shape_w > 0:
                width = shape_w
        return height, width

    # ── VisionProvider interface ───────────────────────────────────────

    async def detect(
        self,
        image: Any,
        confidence: float | None = None,
        iou: float | None = None,
    ) -> DetectionResult:
        await self._ensure_model()
        if self.session is None:
            return DetectionResult(
                model=self.model_name,
                available=False,
                error=self.error or "model not loaded",
            )
        try:
            bgr = _as_bgr_array(image)
        except Exception as exc:  # noqa: BLE001
            return DetectionResult(model=self.model_name, available=False, error=f"invalid image: {exc}")
        height, width = bgr.shape[:2]
        conf = float(confidence if confidence is not None else self.confidence_threshold)
        loop = asyncio.get_running_loop()
        start = time.perf_counter()
        try:
            detections = await loop.run_in_executor(None, self._predict_sync, bgr, conf)
        except Exception as exc:  # noqa: BLE001
            logger.exception("RF-DETR inference failed")
            return DetectionResult(
                model=self.model_name,
                image_width=int(width),
                image_height=int(height),
                available=False,
                error=f"inference failed: {exc}",
            )
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        return DetectionResult(
            detections=detections,
            image_width=int(width),
            image_height=int(height),
            model=self.model_name,
            inference_ms=elapsed_ms,
        )

    def model_status(self) -> dict[str, Any]:
        model_path = self._resolve_model_path()
        exists = Path(model_path).exists()
        input_h, input_w = self._model_input_size()
        return {
            "plugin": self.name,
            "model": self.model_name,
            "loaded": self.session is not None,
            "available": exists,
            "model_path": model_path,
            "weights_exists": exists,
            "device": self.device,
            "providers": self._providers_used,
            "backend": "onnxruntime",
            "enabled": self.enabled,
            "input_name": self._input_name,
            "input_size": [input_h, input_w],
            "output_names": self._output_names,
            "confidence_threshold": self.confidence_threshold,
            "num_select": self.num_select,
            "classes": 80,
            "error": self.error,
        }

    # ── synchronous helpers (run in executor) ──────────────────────────

    def _predict_sync(self, bgr: np.ndarray, confidence: float) -> list[BoundingBox]:
        height, width = bgr.shape[:2]
        in_h, in_w = self._model_input_size()
        rgb = np.ascontiguousarray(bgr[:, :, ::-1])
        tensor = preprocess_rgb(rgb, in_h, in_w)
        assert self.session is not None and self._input_name is not None
        raw = self.session.run(None, {self._input_name: tensor})
        outputs = {name: arr for name, arr in zip(self._output_names, raw, strict=False)}
        boxes, logits = self._outputs_by_name(outputs, raw)
        return decode_detections(
            np.asarray(boxes)[0],
            np.asarray(logits)[0],
            int(width),
            int(height),
            confidence=confidence,
            num_select=self.num_select,
        )

    @staticmethod
    def _outputs_by_name(outputs: dict[str, Any], raw: list[Any]) -> tuple[Any, Any]:
        """Pick (dets, labels) outputs by tensor name, with a shape fallback."""
        boxes = next((v for k, v in outputs.items() if "dets" in k), None)
        logits = next((v for k, v in outputs.items() if "labels" in k), None)
        if boxes is not None and logits is not None:
            return boxes, logits
        box_candidates = [a for a in raw if np.asarray(a).ndim == 3 and np.asarray(a).shape[-1] == 4]
        logit_candidates = [a for a in raw if np.asarray(a).ndim == 3 and np.asarray(a).shape[-1] != 4]
        if len(box_candidates) == 1 and len(logit_candidates) == 1:
            return box_candidates[0], logit_candidates[0]
        if len(raw) == 2:  # positional order preserved by ONNX: dets, labels
            return raw[0], raw[1]
        raise ValueError(
            f"could not identify RF-DETR outputs by name (names={list(outputs)}); "
            f"shapes={[list(np.asarray(a).shape) for a in raw]}"
        )

    # ── tools ──────────────────────────────────────────────────────────

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name="rfdetr.detect",
                description=(
                    "Detect objects in a base64-encoded image (JPEG/PNG) with RF-DETR "
                    "(ONNX Runtime) and return labelled bounding boxes."
                ),
                handler=self._tool_detect,
                parameters={
                    "type": "object",
                    "properties": {
                        "image_b64": {
                            "type": "string",
                            "description": "Base64-encoded JPEG or PNG image bytes",
                        },
                        "confidence": {
                            "type": "number",
                            "description": "Confidence threshold 0..1 (default from config)",
                        },
                    },
                    "required": ["image_b64"],
                },
                safety="safe",
                category="vision",
            ),
            ToolSpec(
                name="rfdetr.status",
                description="Report RF-DETR backend, model, weights and device status.",
                handler=self._tool_status,
                parameters={"type": "object", "properties": {}, "required": []},
                safety="safe",
                category="vision",
            ),
        ]

    async def _tool_detect(
        self,
        image_b64: str,
        confidence: float | None = None,
    ) -> dict[str, Any]:
        try:
            image = decode_image_b64(image_b64)
        except Exception as exc:  # noqa: BLE001
            return {
                "available": False,
                "error": f"invalid image: {exc}",
                "detections": [],
            }
        result = await self.detect(image, confidence=confidence)
        await self._publish_detection(result, source="image")
        return result.to_dict()

    async def _tool_status(self) -> dict[str, Any]:
        return self.model_status()

    async def _publish_detection(self, result: DetectionResult, source: str) -> None:
        """Emit an `rfdetr.detection` event when the bus is available."""
        events = getattr(self._ctx, "events", None) if self._ctx else None
        if events is None or not result.available:
            return
        try:
            await events.publish(
                "rfdetr.detection",
                {
                    "source": source,
                    "count": len(result.detections),
                    "counts": result.counts(),
                    "model": result.model,
                },
                source=self.name,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Failed to publish rfdetr.detection: %s", exc)


Plugin = RFDETRVisionPlugin

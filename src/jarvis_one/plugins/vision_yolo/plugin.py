"""
YOLO Vision Plugin — object detection via Ultralytics YOLOv8.

Local-first: weights are loaded from ``models/vision`` and are never
downloaded unless ``vision.auto_download`` is enabled in the config. When the
backend or weights are missing the plugin degrades gracefully and reports the
reason instead of crashing the kernel.
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import time
from pathlib import Path
from typing import Any, Optional

import numpy as np

from jarvis_one.platform.paths import MODELS_DIR
from jarvis_one.platform.plugin import PluginContext, ToolSpec
from jarvis_one.platform.vision import (
    BoundingBox,
    COCO_CLASSES,
    DetectionResult,
    VisionConfig,
)
from jarvis_one.platform.vision_providers import VisionProvider

logger = logging.getLogger("jarvis_one.plugins.vision_yolo")

_WEIGHTS_DIR = MODELS_DIR / "vision"


class YOLOVisionPlugin(VisionProvider):
    """YOLOv8 object detection exposed as `vision.*` tools."""

    name = "vision_yolo"
    version = "1.0.0"
    capabilities = ("vision", "object_detection")

    def __init__(self) -> None:
        self.config = VisionConfig()
        self.model = None
        self.model_path: Optional[str] = None
        self.backend = "ultralytics"
        self.error: Optional[str] = None
        self._load_lock: Optional[asyncio.Lock] = None
        self._ctx: Optional[PluginContext] = None

    # ── lifecycle ──────────────────────────────────────────────────────

    async def setup(self, context: PluginContext) -> None:
        self._ctx = context
        self._load_lock = asyncio.Lock()
        cfg = (context.settings.get("vision", {}) if context.settings else {}) or {}
        self.config = VisionConfig(
            enabled=bool(cfg.get("enabled", False)),
            model=str(cfg.get("model", "yolov8n")),
            device=str(cfg.get("device", "cpu")),
            camera_index=int(cfg.get("camera_index", 0)),
            confidence_threshold=float(
                cfg.get("confidence_threshold", VisionConfig.confidence_threshold)
            ),
            iou_threshold=float(cfg.get("iou_threshold", VisionConfig.iou_threshold)),
            auto_download=bool(cfg.get("auto_download", False)),
            max_detections=int(cfg.get("max_detections", 300)),
        )
        _WEIGHTS_DIR.mkdir(parents=True, exist_ok=True)
        logger.info(
            "YOLO vision plugin ready: model=%s device=%s auto_download=%s",
            self.config.model,
            self.config.device,
            self.config.auto_download,
        )

    async def teardown(self) -> None:
        self.model = None

    # ── model management ───────────────────────────────────────────────

    def _resolve_model_path(self) -> str:
        """Resolve a model reference to a local weights path when possible."""
        name = self.config.model
        direct = Path(name)
        if direct.suffix in {".pt", ".onnx"}:
            if direct.exists():
                return str(direct)
            candidate = _WEIGHTS_DIR / direct.name
            return str(candidate) if candidate.exists() else name
        candidate = _WEIGHTS_DIR / f"{name}.pt"
        if candidate.exists():
            return str(candidate)
        return f"{name}.pt"  # Ultralytics will resolve/download if allowed

    def _load_sync(self, model_path: str) -> Any:
        from ultralytics import YOLO  # noqa: PLC0415 - optional dependency

        model = YOLO(model_path)
        device = self.config.device
        if device == "auto":
            try:
                import torch

                device = "cuda" if torch.cuda.is_available() else "cpu"
            except Exception:  # noqa: BLE001
                device = "cpu"
        try:
            model.to(device)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not move YOLO model to %s: %s", device, exc)
        return model

    async def _ensure_model(self) -> None:
        """Load the model on first use. Never raises."""
        if self.model is not None:
            return
        if self._load_lock is None:
            self._load_lock = asyncio.Lock()
        async with self._load_lock:
            if self.model is not None:
                return
            try:
                import importlib.util

                if importlib.util.find_spec("ultralytics") is None:
                    self.error = (
                        "ultralytics is not installed; run "
                        "`uv pip install -r requirements/vision.txt`"
                    )
                    return

                model_path = self._resolve_model_path()
                local_exists = Path(model_path).exists()
                if not local_exists and not self.config.auto_download:
                    self.error = (
                        f"weights not found at {model_path}; place a .pt file in "
                        f"{_WEIGHTS_DIR} or set vision.auto_download=true"
                    )
                    return

                loop = asyncio.get_running_loop()
                self.model = await loop.run_in_executor(None, self._load_sync, model_path)
                self.model_path = model_path
                self.error = None
                logger.info("YOLO model loaded: %s", model_path)
            except Exception as exc:  # noqa: BLE001
                self.error = f"model load failed: {exc}"
                self.model = None
                logger.warning("YOLO model unavailable: %s", exc)

    # ── VisionProvider interface ───────────────────────────────────────

    async def detect(
        self,
        image: Any,
        confidence: Optional[float] = None,
        iou: Optional[float] = None,
    ) -> DetectionResult:
        await self._ensure_model()
        if self.model is None:
            return DetectionResult(
                model=self.config.model,
                available=False,
                error=self.error or "model not loaded",
            )

        arr = _as_bgr_array(image)
        height, width = arr.shape[:2]
        conf = float(confidence if confidence is not None else self.config.confidence_threshold)
        iou_thr = float(iou if iou is not None else self.config.iou_threshold)

        loop = asyncio.get_running_loop()
        start = time.perf_counter()
        try:
            raw = await loop.run_in_executor(
                None, self._predict_sync, arr, conf, iou_thr
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("YOLO inference failed")
            return DetectionResult(
                model=self.config.model,
                image_width=width,
                image_height=height,
                available=False,
                error=f"inference failed: {exc}",
            )
        elapsed_ms = (time.perf_counter() - start) * 1000.0

        detections = [self._to_bbox(box) for box in raw]
        return DetectionResult(
            detections=detections,
            image_width=width,
            image_height=height,
            model=self.config.model,
            inference_ms=elapsed_ms,
        )

    def model_status(self) -> dict[str, Any]:
        return {
            "plugin": self.name,
            "model": self.config.model,
            "loaded": self.model is not None,
            "model_path": self.model_path,
            "device": self.config.device,
            "backend": self.backend,
            "enabled": self.config.enabled,
            "auto_download": self.config.auto_download,
            "confidence_threshold": self.config.confidence_threshold,
            "iou_threshold": self.config.iou_threshold,
            "classes": len(self._class_names()),
            "error": self.error,
        }

    # ── synchronous helpers (run in executor) ──────────────────────────

    def _predict_sync(
        self, image: np.ndarray, confidence: float, iou: float
    ) -> list[Any]:
        results = self.model.predict(
            source=image,
            conf=confidence,
            iou=iou,
            max_det=self.config.max_detections,
            verbose=False,
        )
        if not results:
            return []
        boxes = results[0].boxes
        if boxes is None:
            return []
        return list(boxes)

    def _class_names(self) -> dict[int, str]:
        names = getattr(self.model, "names", None) if self.model is not None else None
        if isinstance(names, dict) and names:
            return {int(k): str(v) for k, v in names.items()}
        if isinstance(names, (list, tuple)) and names:
            return {i: str(v) for i, v in enumerate(names)}
        return {i: name for i, name in enumerate(COCO_CLASSES)}

    def _to_bbox(self, box: Any) -> BoundingBox:
        xyxy = box.xyxy[0].tolist()
        class_id = int(box.cls[0].item())
        confidence = float(box.conf[0].item())
        names = self._class_names()
        return BoundingBox(
            x1=float(xyxy[0]),
            y1=float(xyxy[1]),
            x2=float(xyxy[2]),
            y2=float(xyxy[3]),
            class_id=class_id,
            class_name=names.get(class_id, str(class_id)),
            confidence=confidence,
        )

    def _capture_sync(self, camera_index: int) -> np.ndarray:
        import cv2  # noqa: PLC0415 - optional dependency

        backend = cv2.CAP_DSHOW if hasattr(cv2, "CAP_DSHOW") else 0
        cap = cv2.VideoCapture(camera_index, backend)
        try:
            if not cap.isOpened():
                raise RuntimeError(f"cannot open camera {camera_index}")
            ok, frame = cap.read()
            if not ok or frame is None:
                raise RuntimeError(f"failed to read frame from camera {camera_index}")
            return frame
        finally:
            cap.release()

    # ── tools ──────────────────────────────────────────────────────────

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name="vision.detect",
                description=(
                    "Detect objects in a base64-encoded image (JPEG/PNG) and "
                    "return labelled bounding boxes."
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
                        "iou": {
                            "type": "number",
                            "description": "NMS IoU threshold 0..1 (default from config)",
                        },
                    },
                    "required": ["image_b64"],
                },
                safety="safe",
                category="vision",
            ),
            ToolSpec(
                name="vision.capture",
                description="Capture a frame from a camera and run object detection.",
                handler=self._tool_capture,
                parameters={
                    "type": "object",
                    "properties": {
                        "camera_index": {
                            "type": "integer",
                            "description": "Camera device index (default from config)",
                        },
                        "confidence": {"type": "number"},
                        "iou": {"type": "number"},
                    },
                    "required": [],
                },
                safety="caution",
                category="vision",
            ),
            ToolSpec(
                name="vision.describe",
                description=(
                    "Describe what is visible in a base64-encoded image in plain "
                    "language (e.g. 'I can see 2 people and 1 dog')."
                ),
                handler=self._tool_describe,
                parameters={
                    "type": "object",
                    "properties": {
                        "image_b64": {
                            "type": "string",
                            "description": "Base64-encoded JPEG or PNG image bytes",
                        },
                        "confidence": {"type": "number"},
                    },
                    "required": ["image_b64"],
                },
                safety="safe",
                category="vision",
            ),
            ToolSpec(
                name="vision.status",
                description="Report vision backend, model and device status.",
                handler=self._tool_status,
                parameters={"type": "object", "properties": {}, "required": []},
                safety="safe",
                category="vision",
            ),
            ToolSpec(
                name="vision.classes",
                description="List the object classes the loaded detector can recognise.",
                handler=self._tool_classes,
                parameters={"type": "object", "properties": {}, "required": []},
                safety="safe",
                category="vision",
            ),
        ]

    async def _tool_detect(
        self,
        image_b64: str,
        confidence: Optional[float] = None,
        iou: Optional[float] = None,
    ) -> dict[str, Any]:
        try:
            image = decode_image_b64(image_b64)
        except Exception as exc:  # noqa: BLE001
            return {
                "available": False,
                "error": f"invalid image: {exc}",
                "detections": [],
            }
        result = await self.detect(image, confidence=confidence, iou=iou)
        await self._publish_detection(result, source="image")
        return result.to_dict()

    async def _tool_describe(
        self,
        image_b64: str,
        confidence: Optional[float] = None,
    ) -> dict[str, Any]:
        try:
            image = decode_image_b64(image_b64)
        except Exception as exc:  # noqa: BLE001
            return {
                "available": False,
                "error": f"invalid image: {exc}",
                "description": "",
            }
        result = await self.detect(image, confidence=confidence)
        await self._publish_detection(result, source="image")
        payload = result.to_dict()
        payload["description"] = summarize_detections(result)
        return payload

    async def _tool_capture(
        self,
        camera_index: Optional[int] = None,
        confidence: Optional[float] = None,
        iou: Optional[float] = None,
    ) -> dict[str, Any]:
        try:
            import importlib.util

            if importlib.util.find_spec("cv2") is None:
                return {
                    "available": False,
                    "error": "opencv-python is not installed",
                    "detections": [],
                }
            index = int(camera_index if camera_index is not None else self.config.camera_index)
            loop = asyncio.get_running_loop()
            frame = await loop.run_in_executor(None, self._capture_sync, index)
        except Exception as exc:  # noqa: BLE001
            return {
                "available": False,
                "error": f"capture failed: {exc}",
                "detections": [],
            }
        result = await self.detect(frame, confidence=confidence, iou=iou)
        await self._publish_detection(result, source="camera")
        payload = result.to_dict()
        payload["camera_index"] = index
        return payload

    async def _tool_status(self) -> dict[str, Any]:
        return self.model_status()

    async def _tool_classes(self) -> dict[str, Any]:
        names = self._class_names()
        return {
            "model": self.config.model,
            "classes": [names[i] for i in sorted(names)],
            "count": len(names),
        }

    async def _publish_detection(self, result: DetectionResult, source: str) -> None:
        """Emit a `vision.detection` event when the bus is available."""
        events = getattr(self._ctx, "events", None) if self._ctx else None
        if events is None or not result.available:
            return
        try:
            await events.publish(
                "vision.detection",
                {
                    "source": source,
                    "count": len(result.detections),
                    "counts": result.counts(),
                    "model": result.model,
                },
                source=self.name,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Failed to publish vision.detection: %s", exc)


# ─────────────────────────────────────────────────────────────────────────────
# Image decoding helpers
# ─────────────────────────────────────────────────────────────────────────────

_IRREGULAR_PLURALS = {
    "person": "people",
    "sheep": "sheep",
    "mouse": "mice",
    "teddy bear": "teddy bears",
}


def summarize_detections(result: DetectionResult) -> str:
    """Turn a detection result into a short natural-language description."""
    if not result.available:
        return f"I can't analyse the image: {result.error or 'vision is unavailable'}."
    counts = result.counts()
    if not counts:
        return "I don't see any known objects."
    parts = []
    for name, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        plural = _IRREGULAR_PLURALS.get(name, f"{name}s" if count != 1 else name)
        parts.append(f"{count} {plural}")
    if len(parts) == 1:
        return f"I can see {parts[0]}."
    return "I can see " + ", ".join(parts[:-1]) + f" and {parts[-1]}."


def _as_bgr_array(image: Any) -> np.ndarray:
    """Validate/normalise an image to a contiguous uint8 BGR array."""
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
        from PIL import Image  # noqa: PLC0415 - Pillow is in requirements/vision.txt

        with Image.open(io.BytesIO(raw)) as img:
            rgb = np.asarray(img.convert("RGB"), dtype=np.uint8)
        return np.ascontiguousarray(rgb[:, :, ::-1])


# Export the plugin class for discovery
Plugin = YOLOVisionPlugin

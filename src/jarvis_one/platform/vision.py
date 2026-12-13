"""
Vision data types and constants for JARVIS ONE.

Defines the contracts shared by every vision plugin: frames, bounding boxes,
detection results and the canonical COCO label set. Images are handled as
numpy arrays (H, W, 3) in BGR order, matching OpenCV conventions.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

# ─────────────────────────────────────────────────────────────────────────────
# Image constants
# ─────────────────────────────────────────────────────────────────────────────

DEFAULT_IMAGE_SIZE = 640  # YOLO input resolution
DEFAULT_CONFIDENCE = 0.25
DEFAULT_IOU = 0.45

# Standard 80-class COCO label set used by YOLOv8 detection models.
COCO_CLASSES: tuple[str, ...] = (
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train",
    "truck", "boat", "traffic light", "fire hydrant", "stop sign",
    "parking meter", "bench", "bird", "cat", "dog", "horse", "sheep", "cow",
    "elephant", "bear", "zebra", "giraffe", "backpack", "umbrella", "handbag",
    "tie", "suitcase", "frisbee", "skis", "snowboard", "sports ball", "kite",
    "baseball bat", "baseball glove", "skateboard", "surfboard",
    "tennis racket", "bottle", "wine glass", "cup", "fork", "knife", "spoon",
    "bowl", "banana", "apple", "sandwich", "orange", "broccoli", "carrot",
    "hot dog", "pizza", "donut", "cake", "chair", "couch", "potted plant",
    "bed", "dining table", "toilet", "tv", "laptop", "mouse", "remote",
    "keyboard", "cell phone", "microwave", "oven", "toaster", "sink",
    "refrigerator", "book", "clock", "vase", "scissors", "teddy bear",
    "hair drier", "toothbrush",
)


# ─────────────────────────────────────────────────────────────────────────────
# Dataclasses
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class Frame:
    """A single image frame captured from a camera, file or upload."""

    image: Any  # numpy array, HxWx3, BGR
    timestamp: float = 0.0
    source: str = "unknown"


@dataclass
class BoundingBox:
    """One detected object."""

    x1: float
    y1: float
    x2: float
    y2: float
    class_id: int
    class_name: str
    confidence: float

    @property
    def width(self) -> float:
        return max(0.0, self.x2 - self.x1)

    @property
    def height(self) -> float:
        return max(0.0, self.y2 - self.y1)

    @property
    def area(self) -> float:
        return self.width * self.height

    @property
    def center(self) -> tuple[float, float]:
        return ((self.x1 + self.x2) / 2.0, (self.y1 + self.y2) / 2.0)

    def to_dict(self) -> dict[str, Any]:
        return {
            "x1": round(self.x1, 2),
            "y1": round(self.y1, 2),
            "x2": round(self.x2, 2),
            "y2": round(self.y2, 2),
            "width": round(self.width, 2),
            "height": round(self.height, 2),
            "class_id": self.class_id,
            "class_name": self.class_name,
            "confidence": round(self.confidence, 4),
        }


@dataclass
class DetectionResult:
    """Result of running object detection on one image."""

    detections: list[BoundingBox] = field(default_factory=list)
    image_width: int = 0
    image_height: int = 0
    model: str = ""
    inference_ms: float = 0.0
    available: bool = True
    error: Optional[str] = None

    def counts(self) -> dict[str, int]:
        """Aggregate detections into a {class_name: count} mapping."""
        counts: dict[str, int] = {}
        for det in self.detections:
            counts[det.class_name] = counts.get(det.class_name, 0) + 1
        return counts

    def to_dict(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "error": self.error,
            "model": self.model,
            "image_width": self.image_width,
            "image_height": self.image_height,
            "inference_ms": round(self.inference_ms, 2),
            "count": len(self.detections),
            "counts": self.counts(),
            "detections": [det.to_dict() for det in self.detections],
        }


@dataclass
class VisionConfig:
    """Vision stack configuration."""

    enabled: bool = False
    model: str = "yolov8n"
    device: str = "cpu"  # cpu | cuda | auto
    camera_index: int = 0
    confidence_threshold: float = DEFAULT_CONFIDENCE
    iou_threshold: float = DEFAULT_IOU
    auto_download: bool = False
    max_detections: int = 300

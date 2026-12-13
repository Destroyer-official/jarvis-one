"""Unit tests for the YOLO vision plugin and vision data types."""

from __future__ import annotations

import base64
import io

import numpy as np
import pytest

from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.registry import PluginRegistry
from jarvis_one.platform.vision import (
    BoundingBox,
    COCO_CLASSES,
    DetectionResult,
    VisionConfig,
)
from jarvis_one.plugins.vision_yolo.plugin import (
    Plugin as VisionPluginExport,
    YOLOVisionPlugin,
    _as_bgr_array,
    decode_image_b64,
)


def make_context(**settings) -> PluginContext:
    return PluginContext(
        settings=settings,
        events=EventBus(),
        memory=None,
    )


# ── data types ───────────────────────────────────────────────────────────────

def test_coco_classes_has_80_labels():
    assert len(COCO_CLASSES) == 80
    assert COCO_CLASSES[0] == "person"


def test_bounding_box_geometry_and_dict():
    box = BoundingBox(10, 20, 50, 60, 0, "person", 0.9)
    assert box.width == 40
    assert box.height == 40
    assert box.area == 1600
    assert box.center == (30.0, 40.0)
    payload = box.to_dict()
    assert payload["class_name"] == "person"
    assert payload["confidence"] == 0.9


def test_detection_result_counts():
    result = DetectionResult(
        detections=[
            BoundingBox(0, 0, 1, 1, 0, "person", 0.8),
            BoundingBox(1, 1, 2, 2, 0, "person", 0.7),
            BoundingBox(2, 2, 3, 3, 16, "dog", 0.6),
        ],
        image_width=640,
        image_height=480,
        model="yolov8n",
    )
    assert result.counts() == {"person": 2, "dog": 1}
    payload = result.to_dict()
    assert payload["count"] == 3
    assert payload["available"] is True


# ── image helpers ────────────────────────────────────────────────────────────

def test_as_bgr_array_promotes_grayscale_and_strips_alpha():
    gray = np.zeros((10, 10), dtype=np.uint8)
    assert _as_bgr_array(gray).shape == (10, 10, 3)

    rgba = np.zeros((10, 10, 4), dtype=np.uint8)
    assert _as_bgr_array(rgba).shape == (10, 10, 3)

    floats = np.full((4, 4, 3), 300.0, dtype=np.float32)
    out = _as_bgr_array(floats)
    assert out.dtype == np.uint8
    assert out.max() == 255


def test_as_bgr_array_rejects_bad_shape():
    with pytest.raises(ValueError):
        _as_bgr_array(np.zeros((10,), dtype=np.uint8))


def test_decode_image_b64_roundtrip_png():
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (24, 16), color=(10, 120, 200)).save(buffer, format="PNG")
    b64 = base64.b64encode(buffer.getvalue()).decode("ascii")

    image = decode_image_b64(b64)
    assert image.shape == (16, 24, 3)


def test_decode_image_b64_rejects_empty_payload():
    with pytest.raises(ValueError):
        decode_image_b64("")


# ── plugin lifecycle ─────────────────────────────────────────────────────────

def test_plugin_is_discoverable_and_registers_tools():
    reg = PluginRegistry(make_context())
    discovered = reg.discover()
    assert "vision_yolo" in discovered

    plugin = reg.plugins["vision_yolo"]
    assert isinstance(plugin, YOLOVisionPlugin)
    tool_names = {spec.name for spec in plugin.tools()}
    assert {
        "vision.detect",
        "vision.describe",
        "vision.capture",
        "vision.status",
        "vision.classes",
    } <= tool_names


def test_plugin_setup_reads_config_without_loading_model():
    plugin = YOLOVisionPlugin()
    context = make_context(
        vision={
            "enabled": True,
            "model": "yolov8s",
            "device": "cuda",
            "confidence_threshold": 0.4,
            "iou_threshold": 0.5,
        }
    )

    import asyncio

    asyncio.run(plugin.setup(context))

    assert plugin.config.enabled is True
    assert plugin.config.model == "yolov8s"
    assert plugin.config.device == "cuda"
    assert plugin.config.confidence_threshold == 0.4
    assert plugin.model is None  # lazy: never loaded during setup


def test_plugin_is_exported_for_discovery():
    assert VisionPluginExport is YOLOVisionPlugin


# ── graceful degradation ─────────────────────────────────────────────────────

def test_detect_without_weights_reports_unavailable(tmp_path):
    plugin = YOLOVisionPlugin()
    plugin.config = VisionConfig(
        model=str(tmp_path / "definitely-missing"),
        auto_download=False,
    )

    result = __import__("asyncio").run(
        plugin.detect(np.zeros((32, 32, 3), dtype=np.uint8))
    )

    assert isinstance(result, DetectionResult)
    assert result.available is False
    assert result.error
    assert result.detections == []


def test_tool_detect_with_invalid_base64_is_graceful():
    import asyncio

    plugin = YOLOVisionPlugin()
    result = asyncio.run(plugin._tool_detect(image_b64="not-an-image"))
    assert result["available"] is False
    assert "invalid image" in result["error"]


def test_status_and_classes_fall_back_to_coco():
    import asyncio

    plugin = YOLOVisionPlugin()
    plugin.config = VisionConfig(model="yolov8n")

    status = asyncio.run(plugin._tool_status())
    assert status["loaded"] is False
    assert status["model"] == "yolov8n"
    assert status["classes"] == 80

    classes = asyncio.run(plugin._tool_classes())
    assert classes["count"] == 80
    assert classes["classes"][0] == "person"


def test_gateway_exposes_vision_routes():
    from jarvis_one.gateway.app import app

    paths = app.openapi()["paths"]
    assert "/api/vision/detect" in paths
    assert "/api/vision/describe" in paths
    assert "/api/vision/capture" in paths
    assert "/api/vision/status" in paths
    assert "/api/vision/classes" in paths


def test_summarize_detections_is_human_readable():
    from jarvis_one.plugins.vision_yolo.plugin import summarize_detections

    result = DetectionResult(
        detections=[
            BoundingBox(0, 0, 1, 1, 0, "person", 0.9),
            BoundingBox(0, 0, 1, 1, 0, "person", 0.8),
            BoundingBox(0, 0, 1, 1, 16, "dog", 0.7),
        ],
    )
    assert summarize_detections(result) == "I can see 2 people and 1 dog."

    assert summarize_detections(DetectionResult()) == "I don't see any known objects."

    unavailable = DetectionResult(available=False, error="no model")
    assert "no model" in summarize_detections(unavailable)

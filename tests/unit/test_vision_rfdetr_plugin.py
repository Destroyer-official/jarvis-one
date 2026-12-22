"""Unit tests for the RF-DETR (ONNX Runtime) vision plugin.

Covers tool registration, raw-output decoding (sigmoid, top-k, sparse COCO
slot mapping), preprocessing, honest unavailable reporting, and — when the
real exported ``models/vision/rf-detr-nano.onnx`` is present — real
inference on a generated scene image. The real smoke test skips (never
fake-passes) when the weights are absent, and asserts only structural
honesty about detections: a synthetic scene may legitimately yield few or
no detections above threshold.
"""

from __future__ import annotations

import asyncio
import base64
import io
import importlib.util
from pathlib import Path

import numpy as np
import pytest

ORT_AVAILABLE = importlib.util.find_spec("onnxruntime") is not None

from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.registry import PluginRegistry
from jarvis_one.platform.vision import COCO_CLASSES
from jarvis_one.plugins.vision_rfdetr.plugin import (
    Plugin as RFDetrPluginExport,
)
from jarvis_one.plugins.vision_rfdetr.plugin import (
    RFDETRVisionPlugin,
    _as_bgr_array,
    _slot_to_class,
    decode_detections,
    decode_image_b64,
    preprocess_rgb,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
ONNX_PATH = REPO_ROOT / "models" / "vision" / "rf-detr-nano.onnx"
MODEL_PRESENT = ONNX_PATH.is_file()


def make_context(**settings) -> PluginContext:
    return PluginContext(settings=settings, events=EventBus(), memory=None)


def _scene_b64() -> str:
    """A generated 640x480 RGB scene: sky gradient, ground, drawn rectangles."""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (640, 480), color=(135, 180, 220))
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 320, 640, 480], fill=(90, 160, 80))  # ground
    draw.rectangle([80, 140, 220, 320], fill=(180, 90, 60), outline=(40, 20, 10), width=4)
    draw.rectangle([380, 200, 560, 330], fill=(60, 80, 140), outline=(10, 10, 40), width=4)
    draw.ellipse([300, 80, 360, 140], fill=(250, 230, 120), outline=(200, 170, 40))
    buffer = io.BytesIO()
    img.save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


# ── registration / lifecycle ─────────────────────────────────────────────────

def test_plugin_is_discoverable_and_registers_tools():
    reg = PluginRegistry(make_context())
    discovered = reg.discover()
    assert "vision_rfdetr" in discovered

    plugin = reg.plugins["vision_rfdetr"]
    assert isinstance(plugin, RFDETRVisionPlugin)
    tool_names = {spec.name for spec in plugin.tools()}
    assert tool_names == {"rfdetr.detect", "rfdetr.status"}


def test_plugin_is_exported_for_discovery():
    assert RFDetrPluginExport is RFDETRVisionPlugin


def test_plugin_setup_reads_config_without_loading_model(tmp_path):
    onnx = tmp_path / "custom.onnx"
    plugin = RFDETRVisionPlugin()
    context = make_context(
        vision_rfdetr={
            "model_path": str(onnx),
            "device": "cpu",
            "confidence_threshold": 0.42,
            "num_select": 123,
        }
    )
    asyncio.run(plugin.setup(context))

    assert plugin.model_path == str(onnx)
    assert plugin.model_name == "custom"
    assert plugin.device == "cpu"
    assert plugin.confidence_threshold == 0.42
    assert plugin.num_select == 123
    assert plugin.session is None  # lazy: never loaded during setup


# ── raw-output decoding ──────────────────────────────────────────────────────

def test_slot_mapping_sparse_coco_91():
    # 91 slots: slot == COCO category id (slot 0 unused, gaps return None).
    assert _slot_to_class(1, 91) == (0, "person")
    assert _slot_to_class(18, 91) == (16, "dog")  # category 18, COCO index 16
    assert _slot_to_class(90, 91) == (79, "toothbrush")
    assert _slot_to_class(0, 91) is None
    assert _slot_to_class(12, 91) is None  # category gap


def test_slot_mapping_90_and_80_and_generic():
    assert _slot_to_class(0, 90) == (0, "person")  # slot+1 == category id
    assert _slot_to_class(17, 90) == (16, "dog")
    assert _slot_to_class(16, 80) == (16, "dog")  # contiguous head
    assert _slot_to_class(3, 7) == (3, "3")  # generic fine-tuned head


def test_decode_detections_sigmoid_topk_and_pixels():
    # Q=2, C=91: q0/person (slot1) logit 5, q1/dog (slot18) logit 3.
    logits = np.full((2, 91), -10.0, dtype=np.float32)
    logits[0, 1] = 5.0
    logits[1, 18] = 3.0
    boxes = np.array([[0.5, 0.5, 0.4, 0.2], [0.25, 0.5, 0.5, 1.0]], dtype=np.float32)

    detections = decode_detections(boxes, logits, 200, 100, confidence=0.5)

    assert [d.class_name for d in detections] == ["person", "dog"]  # score order
    assert detections[0].class_id == 0
    assert detections[0].confidence == pytest.approx(1 / (1 + np.exp(-5)), rel=1e-5)
    assert (detections[0].x1, detections[0].y1, detections[0].x2, detections[0].y2) == (
        pytest.approx(60.0),
        pytest.approx(40.0),
        pytest.approx(140.0),
        pytest.approx(60.0),
    )
    assert detections[1].class_id == 16
    assert (detections[1].x1, detections[1].x2) == (pytest.approx(0.0), pytest.approx(100.0))


def test_decode_detections_threshold_and_gap_slots():
    logits = np.full((1, 91), -10.0, dtype=np.float32)
    logits[0, 12] = 9.0  # unused COCO gap slot: must be dropped despite score
    logits[0, 1] = 0.0  # sigmoid = 0.5, at/below a 0.6 threshold: dropped
    boxes = np.array([[0.5, 0.5, 0.5, 0.5]], dtype=np.float32)

    assert decode_detections(boxes, logits, 100, 100, confidence=0.6) == []
    kept = decode_detections(boxes, logits, 100, 100, confidence=0.4)
    assert [d.class_name for d in kept] == ["person"]


def test_decode_detections_rejects_bad_shapes():
    with pytest.raises(ValueError):
        decode_detections(np.zeros((2, 5)), np.zeros((2, 91)), 100, 100)
    with pytest.raises(ValueError):
        decode_detections(np.zeros((2, 4)), np.zeros((3, 91)), 100, 100)


def test_outputs_by_name_matches_dets_and_labels():
    boxes = np.zeros((1, 2, 4), dtype=np.float32)
    logits = np.zeros((1, 2, 91), dtype=np.float32)
    picked_boxes, picked_logits = RFDETRVisionPlugin._outputs_by_name(
        {"labels": logits, "dets": boxes}, [logits, boxes]
    )
    assert picked_boxes is boxes
    assert picked_logits is logits


# ── preprocessing ────────────────────────────────────────────────────────────

def test_preprocess_rgb_normalizes_and_keeps_constant_images():
    rgb = np.full((48, 64, 3), 255, dtype=np.uint8)
    tensor = preprocess_rgb(rgb, 24, 32)
    assert tensor.shape == (1, 3, 24, 32)
    assert tensor.dtype == np.float32
    # Constant 255 -> (1 - mean) / std per channel.
    assert tensor[0, 0, 0, 0] == pytest.approx((1 - 0.485) / 0.229, rel=1e-5)
    assert tensor[0, 1, 0, 0] == pytest.approx((1 - 0.456) / 0.224, rel=1e-5)
    assert tensor[0, 2, 0, 0] == pytest.approx((1 - 0.406) / 0.225, rel=1e-5)
    assert np.allclose(tensor, tensor[:, :, :1, :1])


def test_preprocess_rgb_rejects_bad_shape():
    with pytest.raises(ValueError):
        preprocess_rgb(np.zeros((10, 10), dtype=np.uint8), 8, 8)


def test_as_bgr_array_promotes_grayscale_and_strips_alpha():
    assert _as_bgr_array(np.zeros((10, 10), dtype=np.uint8)).shape == (10, 10, 3)
    assert _as_bgr_array(np.zeros((10, 10, 4), dtype=np.uint8)).shape == (10, 10, 3)
    with pytest.raises(ValueError):
        _as_bgr_array(np.zeros((10,), dtype=np.uint8))


def test_decode_image_b64_roundtrip_png():
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (24, 16), color=(10, 120, 200)).save(buffer, format="PNG")
    b64 = base64.b64encode(buffer.getvalue()).decode("ascii")
    assert decode_image_b64(b64).shape == (16, 24, 3)
    with pytest.raises(ValueError):
        decode_image_b64("")


# ── graceful degradation ─────────────────────────────────────────────────────

def _plugin_with_missing_weights(tmp_path: Path) -> RFDETRVisionPlugin:
    plugin = RFDETRVisionPlugin()
    plugin.model_path = str(tmp_path / "definitely-missing.onnx")
    return plugin


def test_detect_without_weights_reports_unavailable(tmp_path):
    plugin = _plugin_with_missing_weights(tmp_path)
    result = asyncio.run(plugin.detect(np.zeros((32, 32, 3), dtype=np.uint8)))
    assert result.available is False
    assert result.detections == []
    assert "not found" in (result.error or "")


def test_status_reports_missing_weights(tmp_path):
    plugin = _plugin_with_missing_weights(tmp_path)
    status = asyncio.run(plugin._tool_status())
    assert status["loaded"] is False
    assert status["available"] is False
    assert status["weights_exists"] is False
    assert status["backend"] == "onnxruntime"
    assert status["classes"] == 80


def test_tool_detect_with_invalid_base64_is_graceful():
    plugin = RFDETRVisionPlugin()
    result = asyncio.run(plugin._tool_detect(image_b64="not-an-image"))
    assert result["available"] is False
    assert "invalid image" in result["error"]


# ── real smoke (only when the exported weights are present) ──────────────────

@pytest.mark.skipif(
    not MODEL_PRESENT
    or not ORT_AVAILABLE,
    reason="real rf-detr-nano.onnx or onnxruntime not available",
)
@pytest.mark.integration
@pytest.mark.slow
def test_real_model_detects_on_generated_scene():
    plugin = RFDETRVisionPlugin()
    plugin.model_path = str(ONNX_PATH)
    result = asyncio.run(plugin._tool_detect(image_b64=_scene_b64(), confidence=0.3))

    # The model really ran: session loaded and a well-formed result returned.
    assert result["available"] is True, result
    assert result["model"] == "rf-detr-nano"
    assert result["image_width"] == 640
    assert result["image_height"] == 480
    assert result["inference_ms"] > 0
    assert result["count"] == len(result["detections"]) >= 0
    for det in result["detections"]:
        assert det["class_name"] in COCO_CLASSES
        assert 0.3 < det["confidence"] <= 1.0
        assert 0.0 <= det["x1"] < det["x2"] <= 640.0
        assert 0.0 <= det["y1"] < det["y2"] <= 480.0

    status = asyncio.run(plugin._tool_status())
    assert status["loaded"] is True
    assert status["weights_exists"] is True
    assert "dets" in status["output_names"]
    assert "labels" in status["output_names"]

"""Unit tests for the OmniParser v2 GUI-grounding plugin.

Covers tool registration, the pure helpers (query token overlap, contained
-box filtering, crop geometry, base64 decoding), honest degradation when
weights are missing, and the full ground() flow through the injected
detector/captioner seams (fake-seam structure: seam results are labelled
``injected_*`` and never presented as real model output).

The real smoke test runs only when the genuine OmniParser v2 detector
weights are present at ``models/vision/omniparser/icon_detect/model.pt``
(it has been downloaded and hash-verified); it skips — never fake-passes —
when they are absent. It asserts structural honesty: boxes are plausible
slices of the generated GUI screenshot, captions are explicitly
``unavailable`` (the Florence checkpoint is incompatible with
transformers 5.27 — see the remote-code refusal test), and no query match
is claimed without a caption signal.
"""

from __future__ import annotations

import asyncio
import base64
import io
from pathlib import Path

import pytest

from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.registry import PluginRegistry
from jarvis_one.plugins.vision_omniparser.plugin import (
    EXPECTED_DETECTOR_SHA256,
    EXPECTED_DETECTOR_SIZE,
    OmniParserPlugin,
    crop_for_caption,
    decode_image_b64,
    filter_contained_boxes,
    query_score,
    tokenize_text,
)
from jarvis_one.plugins.vision_omniparser.plugin import (
    Plugin as OmniParserPluginExport,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DETECTOR_PATH = REPO_ROOT / "models" / "vision" / "omniparser" / "icon_detect" / "model.pt"
MODEL_PRESENT = DETECTOR_PATH.is_file()


def make_context(**settings) -> PluginContext:
    return PluginContext(settings=settings, events=EventBus(), memory=None)


def _gui_b64() -> str:
    """Generated 1280x800 GUI-like screenshot with labelled controls."""
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (1280, 800), color=(240, 240, 240))
    draw = ImageDraw.Draw(img)
    draw.rectangle([40, 30, 1240, 770], fill=(255, 255, 255), outline=(120, 120, 120), width=2)
    draw.rectangle([40, 30, 1240, 80], fill=(35, 70, 120))
    try:
        font = ImageFont.load_default(size=22)
        small = ImageFont.load_default(size=20)
    except Exception:  # pragma: no cover - very old Pillow
        font = small = ImageFont.load_default()
    draw.text((60, 45), "Settings", fill=(255, 255, 255), font=font)
    draw.rectangle([1180, 40, 1220, 70], fill=(200, 40, 40), outline=(120, 0, 0), width=2)
    draw.rectangle([60, 190, 700, 240], fill=(255, 255, 255), outline=(80, 140, 200), width=3)
    draw.text((75, 205), "Search settings...", fill=(150, 150, 150), font=small)
    draw.rectangle([720, 190, 900, 240], fill=(35, 110, 200), outline=(20, 70, 140), width=2)
    draw.text((765, 205), "Search", fill=(255, 255, 255), font=small)
    draw.rectangle([830, 680, 1000, 730], fill=(35, 110, 200), outline=(20, 70, 140), width=2)
    draw.text((885, 695), "Save", fill=(255, 255, 255), font=font)
    draw.rectangle([1020, 680, 1190, 730], fill=(240, 240, 240), outline=(120, 120, 120), width=2)
    draw.text((1065, 695), "Cancel", fill=(40, 40, 40), font=font)
    buffer = io.BytesIO()
    img.save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


# ── registration / lifecycle ─────────────────────────────────────────────────


def test_plugin_is_discoverable_and_registers_tools():
    reg = PluginRegistry(make_context())
    discovered = reg.discover()
    assert "vision_omniparser" in discovered

    plugin = reg.plugins["vision_omniparser"]
    assert isinstance(plugin, OmniParserPlugin)
    tool_names = {spec.name for spec in plugin.tools()}
    assert tool_names == {"omniparser.ground", "omniparser.status"}


def test_plugin_is_exported_for_discovery():
    assert OmniParserPluginExport is OmniParserPlugin


def test_setup_reads_config_without_loading_models(tmp_path):
    plugin = OmniParserPlugin()
    context = make_context(
        vision_omniparser={
            "model_path": str(tmp_path / "custom.pt"),
            "caption_path": str(tmp_path / "caps"),
            "device": "cpu",
            "confidence_threshold": 0.42,
            "iou_threshold": 0.33,
        }
    )
    asyncio.run(plugin.setup(context))

    assert plugin.detector_path == tmp_path / "custom.pt"
    assert plugin.caption_dir == tmp_path / "caps"
    assert plugin.confidence_threshold == 0.42
    assert plugin.iou_threshold == 0.33
    assert plugin._model is None  # lazy: nothing loaded during setup
    assert plugin._caption_model is None


# ── pure helpers ─────────────────────────────────────────────────────────────


def test_tokenize_and_query_score():
    assert tokenize_text("Search the Settings-Page!") == ["search", "the", "settings", "page"]
    assert query_score("a blue search button", "search button") == pytest.approx(1.0)
    assert query_score("a blue search button", "search cancel") == pytest.approx(0.5)
    assert query_score("", "search") == 0.0  # no caption -> never a match
    assert query_score("anything", "") == 0.0


def test_filter_contained_boxes_keeps_smaller():
    big = {"bbox_xyxy": [0, 0, 100, 100], "confidence": 0.9}
    small = {"bbox_xyxy": [10, 10, 50, 50], "confidence": 0.8}
    sibling = {"bbox_xyxy": [200, 200, 260, 260], "confidence": 0.7}

    kept = filter_contained_boxes([big, small, sibling])

    assert kept == [small, sibling]


def test_filter_contained_boxes_keeps_partial_overlap():
    a = {"bbox_xyxy": [0, 0, 100, 100], "confidence": 0.9}
    b = {"bbox_xyxy": [50, 50, 150, 150], "confidence": 0.8}  # 25% contained

    assert filter_contained_boxes([a, b]) == [a, b]


def test_crop_for_caption_clips_and_handles_degenerate():
    from PIL import Image

    img = Image.new("RGB", (100, 80), color=(10, 20, 30))
    crop = crop_for_caption(img, [-10, -10, 50, 40])
    assert crop.size == (64, 64)
    degenerate = crop_for_caption(img, [90, 70, 90, 70])
    assert degenerate.size == (64, 64)


def test_decode_image_b64_roundtrip_and_data_url():
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (24, 16), color=(10, 120, 200)).save(buffer, format="PNG")
    b64 = base64.b64encode(buffer.getvalue()).decode("ascii")

    assert decode_image_b64(b64).size == (24, 16)
    assert decode_image_b64(f"data:image/png;base64,{b64}").size == (24, 16)
    with pytest.raises(ValueError):
        decode_image_b64("")
    with pytest.raises(ValueError):
        decode_image_b64("not-an-image!!")


# ── honest degradation without weights ───────────────────────────────────────


def test_ground_without_weights_reports_unavailable(tmp_path):
    pytest.importorskip("ultralytics")
    plugin = OmniParserPlugin()
    plugin.detector_path = tmp_path / "missing.pt"
    plugin.caption_dir = tmp_path / "missing_caps"

    result = asyncio.run(plugin.ground(_gui_b64(), query="search"))

    assert result["available"] is False
    assert result["elements"] == []
    assert result["best_match"] is None
    assert "not found" in (result["error"] or "")
    assert str(tmp_path / "missing.pt") in result["error"]


def test_status_reports_missing_weights(tmp_path):
    plugin = OmniParserPlugin()
    plugin.detector_path = tmp_path / "missing.pt"
    plugin.caption_dir = tmp_path / "missing_caps"

    status = asyncio.run(plugin._tool_status())

    assert status["detector"]["exists"] is False
    assert status["detector"]["loaded"] is False
    assert status["captioner"]["available"] is False
    assert status["captioner"]["weights_exists"] is False
    assert status["ocr"]["available"] is False


def test_ground_with_invalid_base64_is_graceful():
    plugin = OmniParserPlugin()
    result = asyncio.run(plugin.ground("not-an-image"))
    assert result["available"] is False
    assert "invalid image" in result["error"]
    assert result["elements"] == []


# ── fake-seam flow (injected detector + captioner) ───────────────────────────


def _fake_detector(image, confidence, iou):
    assert image.size == (1280, 800)
    return [
        {"bbox_xyxy": [720, 190, 900, 240], "confidence": 0.91, "class_name": "icon"},
        {"bbox_xyxy": [1020, 680, 1190, 730], "confidence": 0.85, "class_name": "icon"},
        # Degenerate + out-of-bounds entries must be dropped/clipped honestly.
        {"bbox_xyxy": [900, 240, 720, 190], "confidence": 0.99, "class_name": "icon"},
        {"bbox_xyxy": [-5, -5, 9999, 9999], "confidence": 0.01, "class_name": "icon"},
    ]


def _fake_captioner(crops):
    assert len(crops) == 2
    assert all(crop.size == (64, 64) for crop in crops)
    return ["a blue search button", "a cancel button"]


def test_ground_with_injected_seams_ranks_query():
    plugin = OmniParserPlugin(detector_fn=_fake_detector, caption_fn=_fake_captioner)

    result = asyncio.run(plugin.ground(_gui_b64(), query="search button"))

    assert result["available"] is True
    assert result["image_width"] == 1280
    assert (
        result["count"] == 2
    )  # degenerate dropped; huge box clipped, then contained-filtered away
    top = result["elements"][0]
    assert top["bbox_xyxy"] == [720.0, 190.0, 900.0, 240.0]
    assert top["caption"] == "a blue search button"
    assert top["caption_source"] == "injected_caption_fn"  # never faked as real
    assert top["query_score"] == pytest.approx(1.0)
    assert result["best_match"] is top
    # "cancel button" shares the token "button" (score 0.5), so both are
    # partial lexical matches; ranking order is what matters.
    assert [m["id"] for m in result["matches"]] == [0, 1]
    assert result["elements"][1]["query_score"] == pytest.approx(0.5)
    assert result["captioner"]["used"] is True
    assert result["ranking"]["method"] == "caption_token_overlap"


def test_ground_without_query_orders_by_confidence_and_claims_no_match():
    plugin = OmniParserPlugin(detector_fn=_fake_detector, caption_fn=_fake_captioner)

    result = asyncio.run(plugin.ground(_gui_b64()))

    assert result["available"] is True
    assert result["best_match"] is None
    assert result["matches"] == []
    assert all(el["query_score"] is None for el in result["elements"])
    confidences = [el["confidence"] for el in result["elements"]]
    assert confidences == sorted(confidences, reverse=True)


def test_ground_with_detector_only_claims_no_query_match(tmp_path):
    # No captioner seam and no caption weights: boxes are real (seam) output,
    # captions must be explicitly unavailable and best_match must stay None
    # even though a query was given.
    plugin = OmniParserPlugin(detector_fn=_fake_detector)
    plugin.caption_dir = tmp_path / "no_caps"

    result = asyncio.run(plugin.ground(_gui_b64(), query="search"))

    assert result["available"] is True
    assert result["count"] == 2
    assert all(el["caption"] == "" for el in result["elements"])
    assert all(el["caption_source"] == "unavailable" for el in result["elements"])
    assert result["best_match"] is None
    assert result["matches"] == []
    assert result["captioner"]["used"] is False
    assert "captioner unavailable" in (result["captioner"]["note"] or "")
    assert result["ranking"]["method"] == "detector_confidence_only_no_caption_signal"


def test_detector_seam_failure_is_reported_not_faked():
    def boom(image, confidence, iou):
        raise RuntimeError("seam exploded")

    plugin = OmniParserPlugin(detector_fn=boom)
    result = asyncio.run(plugin.ground(_gui_b64()))

    assert result["available"] is False
    assert "detector inference failed" in result["error"]
    assert result["elements"] == []


# ── real smoke (only when the genuine weights are present) ───────────────────


@pytest.mark.skipif(not MODEL_PRESENT, reason="OmniParser v2 detector weights not downloaded")
@pytest.mark.integration
@pytest.mark.slow
def test_real_detector_weights_match_official_hash():
    import hashlib

    assert DETECTOR_PATH.stat().st_size == EXPECTED_DETECTOR_SIZE
    digest = hashlib.sha256()
    with DETECTOR_PATH.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    assert digest.hexdigest() == EXPECTED_DETECTOR_SHA256


@pytest.mark.skipif(not MODEL_PRESENT, reason="OmniParser v2 detector weights not downloaded")
@pytest.mark.integration
@pytest.mark.slow
def test_real_model_grounds_generated_gui():
    plugin = OmniParserPlugin()
    plugin.detector_path = DETECTOR_PATH
    plugin.caption_dir = DETECTOR_PATH.parent.parent / "icon_caption"

    result = asyncio.run(plugin.ground(_gui_b64(), query="search", use_captioner=False))

    # The real detector ran on the generated screenshot.
    assert result["available"] is True, result
    assert result["image_width"] == 1280
    assert result["image_height"] == 800
    assert result["inference_ms"] > 0
    assert result["count"] == len(result["elements"]) >= 3
    for element in result["elements"]:
        x1, y1, x2, y2 = element["bbox_xyxy"]
        assert 0.0 <= x1 < x2 <= 1280.0
        assert 0.0 <= y1 < y2 <= 800.0
        assert 0.0 < element["confidence"] <= 1.0
        assert element["class_name"] == "icon"
    # The drawn Search button / input are found in the right places.
    search_button = [720, 190, 900, 240]
    assert any(
        abs(el["bbox_xyxy"][0] - search_button[0]) <= 25
        and abs(el["bbox_xyxy"][1] - search_button[1]) <= 25
        and abs(el["bbox_xyxy"][2] - search_button[2]) <= 25
        and abs(el["bbox_xyxy"][3] - search_button[3]) <= 25
        for el in result["elements"]
    )
    # Captioner was explicitly disabled: captions empty, labelled as such,
    # and no query match claimed without a caption signal.
    assert all(el["caption"] == "" for el in result["elements"])
    assert result["best_match"] is None


def test_remote_code_caption_checkpoint_is_refused_loudly(tmp_path):
    """The official Florence checkpoint is remote-code era; with
    transformers 5.27 native loading would silently mismatch weights
    (keys ``language_model.model.*`` vs native ``model.language_model.*``)
    and upstream remote code crashes (``forced_bos_token_id``). The plugin
    must refuse it and degrade to boxes with empty, labelled captions."""
    import json

    caps = tmp_path / "icon_caption"
    caps.mkdir()
    (caps / "config.json").write_text(
        json.dumps(
            {
                "auto_map": {"AutoConfig": "x--configuration_florence2.Florence2Config"},
                "text_config": {"model_type": "florence2_language", "vocab_size": 51289},
            }
        ),
        encoding="utf-8",
    )
    (caps / "model.safetensors").write_bytes(b"dummy")
    for name in (
        "preprocessor_config.json",
        "tokenizer.json",
        "tokenizer_config.json",
        "vocab.json",
    ):
        (caps / name).write_text("{}", encoding="utf-8")

    plugin = OmniParserPlugin(detector_fn=_fake_detector)
    plugin.caption_dir = caps

    with pytest.raises(RuntimeError, match="remote-code"):
        plugin._load_captioner_sync()

    result = asyncio.run(plugin.ground(_gui_b64(), query="search"))
    assert result["available"] is True
    assert result["count"] == 2
    assert result["captioner"]["used"] is False
    assert "remote-code" in (result["captioner"]["error"] or "")
    assert all(el["caption"] == "" for el in result["elements"])
    assert result["best_match"] is None

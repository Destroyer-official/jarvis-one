"""Unit tests for the Qwen3-VL vision-language plugin.

Most tests inject a fake llama loader/handler through the plugin seams
(no real inference). One smoke test at the bottom runs REAL CPU inference
with the downloaded Qwen3-VL GGUF + mmproj; it is skipped only when those
model files (or the llama_cpp runtime) are absent.
"""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import io
from pathlib import Path

import pytest

from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.registry import PluginRegistry
from jarvis_one.plugins.vision_vlm.plugin import (
    AUTO_GPU_LAYERS,
    DEFAULT_MODEL_DIR,
    MMPROJ_FILENAME,
    MODEL_FILENAME,
    Plugin as VLMPluginExport,
    VLMVisionPlugin,
    decode_image_bytes,
    extract_chat_content,
    parse_n_gpu_layers,
)


# ── test image + fakes ───────────────────────────────────────────────────────

def make_test_image_b64() -> str:
    """A generated 640x420 image: text 'HELLO VLM 42', a red circle, a blue square."""
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (640, 420), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.ellipse([60, 150, 240, 330], fill=(220, 30, 30))          # red circle
    draw.rectangle([400, 150, 580, 330], fill=(30, 60, 220))       # blue square
    font = None
    for candidate in (
        r"C:\Windows\Fonts\arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ):
        if Path(candidate).exists():
            try:
                font = ImageFont.truetype(candidate, 56)
                break
            except Exception:
                continue
    if font is None:
        font = ImageFont.load_default()
    draw.text((70, 60), "HELLO VLM 42", fill=(0, 0, 0), font=font)
    buffer = io.BytesIO()
    img.save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


class FakeLlama:
    instances: list["FakeLlama"] = []

    def __init__(self, model_path=None, chat_handler=None, n_ctx=None, n_gpu_layers=None, verbose=None, **kwargs):
        self.model_path = model_path
        self.chat_handler = chat_handler
        self.n_ctx = n_ctx
        self.n_gpu_layers = n_gpu_layers
        self.kwargs = kwargs
        FakeLlama.instances.append(self)

    def create_chat_completion(self, messages=None, max_tokens=None, temperature=None):
        FakeLlama.last_messages = messages
        FakeLlama.last_max_tokens = max_tokens
        FakeLlama.last_temperature = temperature
        user = next(m for m in messages if m["role"] == "user")
        text_part = next(p["text"] for p in user["content"] if p["type"] == "text")
        return {"choices": [{"message": {"content": f"fake reply to: {text_part[:40]}"}}]}


class FakeHandler:
    def __init__(self, clip_model_path):
        self.clip_model_path = clip_model_path


class FlakyGpuLlama(FakeLlama):
    """Fails any GPU-offload load, succeeds on CPU — exercises auto fallback."""

    attempts: list = []

    def __init__(self, model_path=None, chat_handler=None, n_ctx=None, n_gpu_layers=None, verbose=None, **kwargs):
        type(self).attempts.append(n_gpu_layers)
        if (n_gpu_layers or 0) > 0:
            raise RuntimeError("fake vulkan device lost")
        super().__init__(
            model_path=model_path, chat_handler=chat_handler, n_ctx=n_ctx,
            n_gpu_layers=n_gpu_layers, verbose=verbose, **kwargs,
        )


def make_context(**settings) -> PluginContext:
    return PluginContext(settings=settings, events=EventBus(), memory=None)


def make_plugin(tmp_path, *, with_files=True, handler_factory=None):
    FakeLlama.instances.clear()
    if with_files:
        (tmp_path / MODEL_FILENAME).write_bytes(b"GGUF-fake-model")
        (tmp_path / MMPROJ_FILENAME).write_bytes(b"GGUF-fake-mmproj")
    return VLMVisionPlugin(
        loader=FakeLlama,
        handler_factory=handler_factory or (lambda clip_model_path: FakeHandler(clip_model_path)),
        model_dir=str(tmp_path),
    )


# ── pure helpers ─────────────────────────────────────────────────────────────

def test_extract_chat_content_variants():
    assert extract_chat_content({"choices": [{"message": {"content": " hi "}}]}) == "hi"
    assert extract_chat_content({"choices": [{"text": " completion "}]}) == "completion"
    assert extract_chat_content(
        {"choices": [{"message": {"content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}}]}
    ) == "ab"
    assert extract_chat_content(" plain ") == "plain"
    assert extract_chat_content({"choices": []}) == ""
    assert extract_chat_content(None) == ""


def test_decode_image_bytes_data_url_and_garbage():
    raw, mime = decode_image_bytes("data:image/png;base64,aGVsbG8=")
    assert raw == b"hello"
    assert mime == "image/png"
    with pytest.raises(ValueError):
        decode_image_bytes("")
    with pytest.raises(ValueError):
        decode_image_bytes("not base64!!!")


# ── lifecycle / discovery ────────────────────────────────────────────────────

def test_plugin_is_exported_and_discoverable():
    assert VLMPluginExport is VLMVisionPlugin
    reg = PluginRegistry(make_context())
    discovered = reg.discover()
    assert "vision_vlm" in discovered
    plugin = reg.plugins["vision_vlm"]
    tool_names = {spec.name for spec in plugin.tools()}
    assert {"vlm.status", "vlm.describe", "vlm.ocr"} <= tool_names


def test_setup_reads_config_without_loading_model(tmp_path):
    plugin = VLMVisionPlugin(loader=FakeLlama, model_dir=str(tmp_path))
    asyncio.run(plugin.setup(make_context(vision_vlm={
        "n_ctx": 8192, "n_threads": 4, "n_gpu_layers": 0,
        "max_tokens": 256, "temperature": 0.1, "chat_handler": "mtmd",
    })))
    assert plugin.model is None  # lazy: nothing loaded during setup
    assert plugin.n_ctx == 8192
    assert plugin.n_threads == 4
    assert plugin.max_tokens == 256
    assert plugin.temperature == 0.1
    assert plugin.chat_handler == "mtmd"
    assert FakeLlama.instances == []


# ── honest status ────────────────────────────────────────────────────────────

def test_status_missing_model_and_mmproj_reports_reason(tmp_path):
    plugin = make_plugin(tmp_path, with_files=False)
    status = asyncio.run(plugin._tool_status())
    assert status["available"] is False
    assert status["model_present"] is False
    assert status["mmproj_present"] is False
    assert MODEL_FILENAME in status["reason"]
    assert MMPROJ_FILENAME in status["reason"]
    assert status["runtime_installed"] is True  # loader seam injected
    assert status["loaded"] is False


def test_status_present_files_available_but_not_loaded(tmp_path):
    plugin = make_plugin(tmp_path)
    status = asyncio.run(plugin._tool_status())
    assert status["available"] is True
    assert status["model_present"] is True
    assert status["mmproj_present"] is True
    assert status["loaded"] is False
    sizes = {f["filename"]: f["size_bytes"] for f in status["files"]}
    assert sizes[MODEL_FILENAME] == len(b"GGUF-fake-model")
    assert sizes[MMPROJ_FILENAME] == len(b"GGUF-fake-mmproj")
    assert FakeLlama.instances == []  # status must not load the model


def test_status_missing_runtime_names_fix(tmp_path, monkeypatch):
    (tmp_path / MODEL_FILENAME).write_bytes(b"x")
    (tmp_path / MMPROJ_FILENAME).write_bytes(b"y")
    real_find_spec = importlib.util.find_spec

    def fake_find_spec(name, package=None):
        if name == "llama_cpp":
            return None
        return real_find_spec(name, package)

    monkeypatch.setattr(importlib.util, "find_spec", fake_find_spec)
    plugin = VLMVisionPlugin(model_dir=str(tmp_path))  # no loader injected
    status = asyncio.run(plugin._tool_status())
    assert status["available"] is False
    assert status["runtime_installed"] is False
    assert status["model_present"] is True
    assert "llama-cpp-python is not installed" in status["reason"]


# ── describe / ocr through the fake seam ─────────────────────────────────────

def test_describe_with_fake_loader_forwards_prompt_and_image(tmp_path):
    handlers: list[FakeHandler] = []

    def factory(clip_model_path):
        handler = FakeHandler(clip_model_path)
        handlers.append(handler)
        return handler

    plugin = make_plugin(tmp_path, handler_factory=factory)
    result = asyncio.run(plugin._tool_describe(make_test_image_b64(), prompt="What colours do you see?"))

    assert result["available"] is True
    assert result["error"] is None
    assert "What colours do you see?" in result["text"]
    assert result["description"] == result["text"] == result["content"]
    # Loader/handler wiring: real model_path, mmproj as clip_model_path.
    assert len(FakeLlama.instances) == 1
    assert FakeLlama.instances[0].model_path == str(tmp_path / MODEL_FILENAME)
    assert handlers and handlers[0].clip_model_path == str(tmp_path / MMPROJ_FILENAME)
    # Chat completion carried a data-URL image plus the prompt text.
    user = next(m for m in FakeLlama.last_messages if m["role"] == "user")
    image_part = next(p for p in user["content"] if p["type"] == "image_url")
    assert image_part["image_url"]["url"].startswith("data:image/png;base64,")


def test_describe_default_prompt_and_lazy_single_load(tmp_path):
    plugin = make_plugin(tmp_path)
    image = make_test_image_b64()
    first = asyncio.run(plugin._tool_describe(image))
    second = asyncio.run(plugin._tool_describe(image, prompt="shorter"))
    assert first["available"] is True and second["available"] is True
    assert "Describe this image" in first["text"]
    assert len(FakeLlama.instances) == 1  # loaded once, reused


def test_ocr_with_fake_loader(tmp_path):
    plugin = make_plugin(tmp_path)
    result = asyncio.run(plugin._tool_ocr(make_test_image_b64()))
    assert result["available"] is True
    assert "Extract all visible text" in result["text"]
    assert result["ocr_text"] == result["text"]


# ── n_gpu_layers: parse / auto probe / CPU fallback (fake loaders) ───────────

def test_parse_n_gpu_layers_variants():
    assert parse_n_gpu_layers(0) == 0
    assert parse_n_gpu_layers(99) == 99
    assert parse_n_gpu_layers("42") == 42
    assert parse_n_gpu_layers("auto") == "auto"
    assert parse_n_gpu_layers(" AUTO ") == "auto"
    assert parse_n_gpu_layers(-1) == "auto"
    for bad in ("fast", -2, True, None, 1.5):
        with pytest.raises(ValueError):
            parse_n_gpu_layers(bad)


def _gpu_test_plugin(tmp_path, loader, *, n_gpu_layers, gpu_probe):
    (tmp_path / MODEL_FILENAME).write_bytes(b"GGUF-fake-model")
    (tmp_path / MMPROJ_FILENAME).write_bytes(b"GGUF-fake-mmproj")
    return VLMVisionPlugin(
        loader=loader,
        handler_factory=lambda clip_model_path: FakeHandler(clip_model_path),
        model_dir=str(tmp_path),
        n_gpu_layers=n_gpu_layers,
        gpu_probe=gpu_probe,
    )


def test_auto_gpu_layers_falls_back_to_cpu_on_gpu_load_failure(tmp_path):
    FakeLlama.instances.clear()
    FlakyGpuLlama.attempts.clear()
    plugin = _gpu_test_plugin(tmp_path, FlakyGpuLlama, n_gpu_layers="auto", gpu_probe=lambda: True)
    result = asyncio.run(plugin._tool_describe(make_test_image_b64()))
    assert result["available"] is True
    assert FlakyGpuLlama.attempts == [AUTO_GPU_LAYERS, 0]  # GPU tried, then CPU
    assert result["n_gpu_layers"] == 0
    assert "fell back to CPU" in result["gpu_fallback_reason"]
    assert "fake vulkan device lost" in result["gpu_fallback_reason"]
    status = asyncio.run(plugin._tool_status())
    assert status["gpu_layers_mode"] == "auto"
    assert status["active_n_gpu_layers"] == 0
    assert status["gpu_offload_supported"] is True


def test_auto_gpu_layers_probe_false_loads_cpu_once(tmp_path):
    FakeLlama.instances.clear()
    plugin = _gpu_test_plugin(tmp_path, FakeLlama, n_gpu_layers=-1, gpu_probe=lambda: False)
    result = asyncio.run(plugin._tool_describe(make_test_image_b64()))
    assert result["available"] is True
    assert [i.n_gpu_layers for i in FakeLlama.instances] == [0]
    assert result["n_gpu_layers"] == 0
    assert result["gpu_fallback_reason"] is None


def test_auto_gpu_layers_success_keeps_offload(tmp_path):
    FakeLlama.instances.clear()
    plugin = _gpu_test_plugin(tmp_path, FakeLlama, n_gpu_layers="auto", gpu_probe=lambda: True)
    result = asyncio.run(plugin._tool_describe(make_test_image_b64()))
    assert result["available"] is True
    assert [i.n_gpu_layers for i in FakeLlama.instances] == [AUTO_GPU_LAYERS]
    assert result["n_gpu_layers"] == AUTO_GPU_LAYERS
    assert result["gpu_fallback_reason"] is None


def test_explicit_gpu_layers_failure_does_not_fall_back(tmp_path):
    FakeLlama.instances.clear()
    FlakyGpuLlama.attempts.clear()
    plugin = _gpu_test_plugin(tmp_path, FlakyGpuLlama, n_gpu_layers=99, gpu_probe=lambda: True)
    result = asyncio.run(plugin._tool_describe(make_test_image_b64()))
    assert result["available"] is False
    assert FlakyGpuLlama.attempts == [99]  # explicit setting honoured: no silent CPU retry
    assert "model load failed" in result["reason"]


def test_setup_auto_n_gpu_layers_and_invalid_value_keeps_prior(tmp_path):
    plugin = VLMVisionPlugin(loader=FakeLlama, model_dir=str(tmp_path))
    asyncio.run(plugin.setup(make_context(vision_vlm={"n_gpu_layers": "auto"})))
    assert plugin.n_gpu_layers == "auto"
    assert plugin.model is None  # still lazy
    status = asyncio.run(plugin._tool_status())
    assert status["n_gpu_layers"] == "auto"
    assert status["gpu_layers_mode"] == "auto"
    asyncio.run(plugin.setup(make_context(vision_vlm={"n_gpu_layers": "fast"})))
    assert plugin.n_gpu_layers == "auto"  # invalid config logged, prior value kept


def test_describe_when_model_missing_never_loads(tmp_path):
    plugin = make_plugin(tmp_path, with_files=False)
    result = asyncio.run(plugin._tool_describe(make_test_image_b64()))
    assert result["available"] is False
    assert result["text"] == ""
    assert MODEL_FILENAME in result["reason"]
    assert FakeLlama.instances == []


def test_describe_invalid_image_is_graceful(tmp_path):
    plugin = make_plugin(tmp_path)
    bad_b64 = asyncio.run(plugin._tool_describe("not base64!!!"))
    assert bad_b64["available"] is False
    assert "invalid image" in bad_b64["error"]

    not_an_image = base64.b64encode(b"definitely not an image").decode("ascii")
    bad_bytes = asyncio.run(plugin._tool_ocr(not_an_image))
    assert bad_bytes["available"] is False
    assert "invalid image" in bad_bytes["error"]


# ── real-inference smoke (runs when the downloaded weights are present) ─────

_REAL_MODEL = DEFAULT_MODEL_DIR / MODEL_FILENAME
_REAL_MMPROJ = DEFAULT_MODEL_DIR / MMPROJ_FILENAME


@pytest.mark.skipif(
    not (_REAL_MODEL.is_file() and _REAL_MMPROJ.is_file()
         and importlib.util.find_spec("llama_cpp") is not None),
    reason="Qwen3-VL GGUF/mmproj or llama_cpp runtime absent",
)
def test_real_qwen3_vl_describe_and_ocr_on_generated_image():
    plugin = VLMVisionPlugin()

    async def _run():
        status = await plugin._tool_status()
        assert status["available"] is True, status["reason"]
        image = make_test_image_b64()
        described = await plugin._tool_describe(
            image,
            prompt="Describe this image, including any text and the shapes/colours you see.",
            max_tokens=256,
            temperature=0.0,
        )
        ocr = await plugin._tool_ocr(image, max_tokens=128, temperature=0.0)
        return described, ocr

    described, ocr = asyncio.run(_run())
    print("\nREAL vlm.describe:", described.get("text"))
    print("REAL vlm.ocr:", ocr.get("text"))
    assert described["available"] is True, described.get("error")
    assert len(described["text"]) > 20
    lowered = described["text"].lower()
    hits = sum(word in lowered for word in ("red", "blue", "circle", "square", "rectangle", "hello", "42"))
    assert hits >= 2, described["text"]
    assert ocr["available"] is True, ocr.get("error")
    assert "hello" in ocr["text"].lower()
    assert "42" in ocr["text"]

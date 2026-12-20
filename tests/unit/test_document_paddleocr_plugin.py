"""Unit tests for the PaddleOCR-VL document parsing plugin.

Most tests inject a fake subprocess runner through the plugin seam (no real
paddle import, no real subprocess). One smoke test at the bottom runs REAL
CPU inference through the isolated env when it and the downloaded weights
are present; it is marked integration/slow and skipped otherwise.
"""

from __future__ import annotations

import asyncio
import os
import base64
import io
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from jarvis_one.platform.events import EventBus
from jarvis_one.platform.paths import ARTIFACTS_DIR
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.registry import PluginRegistry
from jarvis_one.plugins.document_paddleocr.plugin import (
    DocumentPaddleOCRPlugin,
)
from jarvis_one.plugins.document_paddleocr.plugin import (
    Plugin as PaddleOCRPluginExport,
)
from jarvis_one.plugins.document_paddleocr.worker import _find_blocks, _sanitize


def make_context(**settings) -> PluginContext:
    return PluginContext(settings=settings, events=EventBus(), memory=None)


def make_test_image_b64() -> str:
    """A generated document-like image: heading text plus a ruled table cell."""
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (900, 500), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=28) if hasattr(ImageFont, "load_default") else None
    draw.text((40, 30), "Quarterly Sales Report", fill=(0, 0, 0), font=font)
    draw.rectangle([40, 120, 860, 300], outline=(0, 0, 0), width=3)
    draw.text((60, 170), "Total $16,200", fill=(0, 0, 0), font=font)
    buffer = io.BytesIO()
    img.save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def build_fake_env(root: Path) -> tuple[Path, Path]:
    """Create a minimal fake paddle-env + model cache under ``root``."""
    env_dir = root / "paddle-env"
    for pkg in ("paddle", "paddleocr", "paddlex"):
        pkg_dir = env_dir / pkg
        pkg_dir.mkdir(parents=True, exist_ok=True)
        (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    cache = root / "paddle-cache"
    vl_dir = cache / "official_models" / "PaddleOCR-VL"
    vl_dir.mkdir(parents=True, exist_ok=True)
    (vl_dir / "model.safetensors").write_bytes(b"fake-vl-weights")
    layout_dir = cache / "official_models" / "PP-DocLayoutV2"
    layout_dir.mkdir(parents=True, exist_ok=True)
    (layout_dir / "inference.pdiparams").write_bytes(b"fake-layout-weights")
    return env_dir, cache


class FakeRunner:
    """Records the command/env and writes a canned worker envelope."""

    def __init__(self, envelope=None, returncode=0, stdout="", stderr=""):
        self.envelope = envelope or {
            "available": True,
            "error": None,
            "markdown": "## Quarterly Sales Report\n\nTotal $16,200",
            "blocks": [
                {"block_label": "paragraph_title", "block_content": "Quarterly Sales Report"},
                {"block_label": "text", "block_content": "Total $16,200"},
            ],
            "n_results": 1,
            "predict_seconds": 1.5,
        }
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.calls: list[dict] = []

    def __call__(self, cmd, env, timeout_s):
        self.calls.append({"cmd": list(cmd), "env": dict(env), "timeout_s": timeout_s})
        envelope_path = Path(cmd[cmd.index("--envelope") + 1])
        envelope_path.parent.mkdir(parents=True, exist_ok=True)
        envelope_path.write_text(json.dumps(self.envelope), encoding="utf-8")
        image_arg = Path(cmd[cmd.index("--image") + 1])
        assert image_arg.is_file(), "worker image input must exist during the run"
        return SimpleNamespace(returncode=self.returncode, stdout=self.stdout, stderr=self.stderr)


def make_plugin(tmp_path, runner=None):
    env_dir, cache = build_fake_env(tmp_path)
    return DocumentPaddleOCRPlugin(
        runner=runner or FakeRunner(),
        python_path=sys.executable,
        paddle_env=str(env_dir),
        cache_home=str(cache),
    )


# ── worker pure helpers ──────────────────────────────────────────────────────

def test_worker_helpers_sanitize_and_find_blocks():
    assert _sanitize({"a": [1, 2]}) == {"a": [1, 2]}

    class FakeArray:
        def tolist(self):
            return [1, 2, 3]

    assert _sanitize(FakeArray()) == [1, 2, 3]
    payload = {"res": {"parsing_res_list": [{"block_label": "text"}]}}
    assert _find_blocks(payload) == [{"block_label": "text"}]
    assert _find_blocks({"nope": []}) == []


# ── lifecycle / discovery ────────────────────────────────────────────────────

def test_plugin_is_exported_and_discoverable():
    assert PaddleOCRPluginExport is DocumentPaddleOCRPlugin
    reg = PluginRegistry(make_context())
    discovered = reg.discover()
    assert "document_paddleocr" in discovered
    tool_names = {spec.name for spec in reg.plugins["document_paddleocr"].tools()}
    assert {"document_paddleocr.status", "document_paddleocr.parse"} <= tool_names


def test_setup_reads_config_without_spawning(tmp_path):
    runner = FakeRunner()
    plugin = make_plugin(tmp_path, runner=runner)
    asyncio.run(plugin.setup(make_context(document_paddleocr={
        "pipeline_version": "v1.6", "device": "cpu", "timeout_s": 42,
    })))
    assert plugin.pipeline_version == "v1.6"
    assert plugin.timeout_s == 42.0
    assert runner.calls == []


# ── honest status ────────────────────────────────────────────────────────────

def test_status_missing_everything_reports_reason_and_install_hint(tmp_path):
    plugin = DocumentPaddleOCRPlugin(
        runner=FakeRunner(),
        python_path=str(tmp_path / "no-python.exe"),
        paddle_env=str(tmp_path / "paddle-env"),
        cache_home=str(tmp_path / "paddle-cache"),
    )
    status = asyncio.run(plugin._tool_status())
    assert status["available"] is False
    assert "paddleocr not found" in status["reason"]
    assert "model.safetensors" in status["reason"]
    assert "--target artifacts" in status["reason"]
    assert status["install_hint"]


def test_status_complete_fake_env_available_without_loading(tmp_path):
    runner = FakeRunner()
    plugin = make_plugin(tmp_path, runner=runner)
    status = asyncio.run(plugin._tool_status())
    assert status["available"] is True, status["reason"]
    assert status["vl_weights"]["size_bytes"] == len(b"fake-vl-weights")
    assert status["layout_weights_present"] is True
    assert runner.calls == []  # status must never spawn the worker


# ── parse through the fake subprocess seam ───────────────────────────────────

def test_parse_success_forwards_markdown_and_blocks(tmp_path):
    runner = FakeRunner()
    plugin = make_plugin(tmp_path, runner=runner)
    result = asyncio.run(plugin._tool_parse(make_test_image_b64()))

    assert result["available"] is True, result.get("error")
    assert "Quarterly Sales Report" in result["markdown"]
    assert result["blocks"][0]["block_label"] == "paragraph_title"
    assert len(runner.calls) == 1

    call = runner.calls[0]
    cmd, env = call["cmd"], call["env"]
    assert cmd[0] == sys.executable
    assert "-S" in cmd  # isolated: main-venv site-packages excluded
    assert any(str(part).endswith("worker.py") for part in cmd)
    assert cmd[cmd.index("--pipeline-version") + 1] == "v1"
    assert env["PYTHONPATH"].startswith(str(tmp_path / "paddle-env"))
    assert env["PADDLE_PDX_CACHE_HOME"] == str(tmp_path / "paddle-cache")


def test_parse_via_image_path(tmp_path):
    runner = FakeRunner()
    plugin = make_plugin(tmp_path, runner=runner)
    png = tmp_path / "doc.png"
    png.write_bytes(base64.b64decode(make_test_image_b64()))
    result = asyncio.run(plugin._tool_parse(image_path=str(png)))
    assert result["available"] is True, result.get("error")
    assert result["image"]["width"] == 900


def test_parse_refuses_when_env_missing_and_never_spawns(tmp_path):
    runner = FakeRunner()
    plugin = DocumentPaddleOCRPlugin(
        runner=runner,
        python_path=sys.executable,
        paddle_env=str(tmp_path / "missing-env"),
        cache_home=str(tmp_path / "missing-cache"),
    )
    result = asyncio.run(plugin._tool_parse(make_test_image_b64()))
    assert result["available"] is False
    assert "--target" in result["error"]
    assert runner.calls == []


def test_parse_worker_failure_reports_envelope_and_stderr(tmp_path):
    runner = FakeRunner(
        envelope={"available": False, "error": "RuntimeError: boom", "markdown": "", "blocks": []},
        returncode=2,
        stdout="some paddle log",
        stderr="worker exploded",
    )
    plugin = make_plugin(tmp_path, runner=runner)
    result = asyncio.run(plugin._tool_parse(make_test_image_b64()))
    assert result["available"] is False
    assert "exit 2" in result["error"]
    assert "RuntimeError: boom" in result["error"] or "worker exploded" in result["error"]


def test_parse_timeout_is_graceful(tmp_path):
    def timing_out(cmd, env, timeout_s):
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout_s)

    plugin = make_plugin(tmp_path, runner=timing_out)
    result = asyncio.run(plugin._tool_parse(make_test_image_b64(), timeout_s=5))
    assert result["available"] is False
    assert "timed out" in result["error"]


def test_parse_invalid_images_are_graceful_and_never_spawn(tmp_path):
    runner = FakeRunner()
    plugin = make_plugin(tmp_path, runner=runner)

    bad_b64 = asyncio.run(plugin._tool_parse("not base64!!!"))
    assert bad_b64["available"] is False
    assert "invalid image" in bad_b64["error"]

    not_an_image = asyncio.run(
        plugin._tool_parse(base64.b64encode(b"definitely not an image").decode("ascii"))
    )
    assert not_an_image["available"] is False
    assert "invalid image" in not_an_image["error"]

    empty = asyncio.run(plugin._tool_parse())
    assert empty["available"] is False
    assert runner.calls == []


# ── real-inference smoke (isolated env + downloaded weights present) ─────────

_REAL_ENV = ARTIFACTS_DIR / "paddle-env" / "paddleocr"
_REAL_VL = (
    ARTIFACTS_DIR / "paddle-cache" / "official_models" / "PaddleOCR-VL" / "model.safetensors"
)
_REAL_PYTHON = ARTIFACTS_DIR / "venv" / "Scripts" / "python.exe"


@pytest.mark.integration
@pytest.mark.slow
@pytest.mark.skipif(
    os.environ.get("JARVIS_RUN_LIVE_OCR") != "1"
    or not (_REAL_ENV.is_dir() and _REAL_VL.is_file() and _REAL_PYTHON.is_file()),
    reason="live PaddleOCR-VL CPU test (minutes, timeout_s=1800); set JARVIS_RUN_LIVE_OCR=1 to run",
)
def test_real_paddleocr_vl_parse_on_generated_document():
    """REAL end-to-end parse via the isolated subprocess (CPU, minutes)."""
    plugin = DocumentPaddleOCRPlugin()

    async def _run():
        status = await plugin._tool_status()
        assert status["available"] is True, status["reason"]
        return await plugin._tool_parse(make_test_image_b64(), timeout_s=1800)

    result = asyncio.run(_run())
    print("\nREAL document_paddleocr.parse markdown:\n", result.get("markdown"))
    print("REAL blocks:", result.get("blocks"))
    assert result["available"] is True, result.get("error")
    assert "Quarterly Sales Report" in result["markdown"]
    assert "16,200" in result["markdown"] or "16200" in result["markdown"]
    assert any(b.get("block_content") for b in result["blocks"])

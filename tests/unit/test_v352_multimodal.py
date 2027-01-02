"""Unit tests for JARVIS v3.5.2 multimodal worker bridge, fail-fast guards, and Suite 15/16 fixes."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from jarvis_one.platform.unified_agent import UnifiedAgent
from jarvis_one.platform.universal_tools import UniversalToolSurface
from jarvis_one.platform.vision_worker_bridge import (
    ocr_extract,
    pdf_extract,
    pdf_render_page,
    qr_decode,
    vision_capabilities,
    vision_inspect,
)


def test_file_op_rejects_binary_image_and_pdf_with_hint(tmp_path: Path) -> None:
    surf = UniversalToolSurface()
    img_p = tmp_path / "a.png"
    img_p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    pdf_p = tmp_path / "b.pdf"
    pdf_p.write_bytes(b"%PDF-1.4\n%test\n")

    try:
        r_img = surf._exec_file_op(action="read", path=str(img_p), content=None, old_str=None, new_str=None, run_id="t1")
        assert r_img["ok"] is False
        assert "ocr.extract" in r_img["error"]

        r_pdf = surf._exec_file_op(action="read", path=str(pdf_p), content=None, old_str=None, new_str=None, run_id="t1")
        assert r_pdf["ok"] is False
        assert "pdf.extract" in r_pdf["error"]
    finally:
        surf.close()


def test_codemode_blocks_giant_b64_dump() -> None:
    surf = UniversalToolSurface()
    try:
        code = "import base64\n" + ("x = 1\n" * 40) + "open('skewed_b64.txt', 'w').write('abc')\n"
        res = surf._exec_codemode(code, session_id="t-b64", run_id="r-b64")
        assert res["ok"] is False
        assert "base64" in res["error"].lower()
    finally:
        surf.close()


def test_pdf_extract_and_render_page_1280x720(tmp_path: Path) -> None:
    pytest.importorskip("pymupdf")
    canvas_mod = pytest.importorskip("reportlab.pdfgen.canvas")
    pdf_p = tmp_path / "spec_test.pdf"
    c = canvas_mod.Canvas(str(pdf_p))
    c.drawString(72, 750, "JARVIS SPEC TABLE ROW 1: CPU Ryzen 3 3200G")
    c.showPage()
    c.drawString(72, 100, "Footer Note Page 2: Verified OK")
    c.save()

    ext = pdf_extract(str(pdf_p))
    assert ext["ok"] is True
    assert ext["page_count"] == 2
    assert "Ryzen 3 3200G" in ext["text"]
    assert "Footer Note Page 2" in ext["text"]

    out_png = tmp_path / "page1.png"
    rnd = pdf_render_page(str(pdf_p), page=1, out_path=str(out_png), width=1280, height=720)
    assert rnd["ok"] is True
    assert rnd["width"] == 1280
    assert rnd["height"] == 720
    assert out_png.is_file()


def test_qr_decode_and_ocr_and_bengali_missing(tmp_path: Path) -> None:
    qrcode = pytest.importorskip("qrcode")
    pytest.importorskip("cv2")
    qr_p = tmp_path / "qr_test.png"
    img_qr = qrcode.make("https://example.com/jarvis-qr-ok")
    img_qr.save(str(qr_p))
    dec = qr_decode(str(qr_p))
    assert dec["ok"] is True
    assert dec["payload"] == "https://example.com/jarvis-qr-ok"

    inv_p = tmp_path / "invoice_test.png"
    im = Image.new("RGB", (900, 180), "white")
    draw = ImageDraw.Draw(im)
    draw.text((20, 60), "Invoice #INV-2026-88 | Total: 4,250 INR | Due: 2027-01-15", fill="black")
    im.save(str(inv_p))
    ocr = ocr_extract(str(inv_p))
    if not ocr.get("ok"):
        pytest.skip(f"OCR backend unavailable in CI: {ocr.get('error')}")
    assert "INV-2026-88" in ocr["text"]

    bn = ocr_extract(str(inv_p), lang="bn")
    if bn.get("ok"):
        assert bn.get("provider") == "ocr_vlm"
    else:
        assert "missing_language_model" in str(bn.get("warning") or bn.get("error"))


def test_vision_capabilities_and_fail_fast_inspect(tmp_path: Path) -> None:
    p = tmp_path / "x.png"
    Image.new("RGB", (64, 64), "white").save(str(p))
    caps = vision_capabilities()
    assert caps["ok"] is True
    if not caps["onnx_providers"]:
        pytest.skip("onnxruntime not installed in CI")
    assert "CPUExecutionProvider" in caps["onnx_providers"]
    ins = vision_inspect(str(p))
    if not caps["vision_vlm_weights_present"]:
        assert ins["ok"] is False
        assert ins["reason"] == "vision_vlm_not_configured"


def test_enforce_constraints_on_synthesized_prose() -> None:
    constraints = {"max_words": 8, "required_suffix": "[CHECK-OK]"}
    long_txt = "Worked: one two three four five six seven eight nine ten"
    out = UnifiedAgent._enforce_constraints_on_prose(long_txt, constraints)
    assert out.endswith("[CHECK-OK]")
    assert len(out.split()) <= 8

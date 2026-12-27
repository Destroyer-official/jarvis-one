# Challange 26 — Vision OCR + 3 Object Detectors -> Python Analytics + Pytest

1. Render synthetic invoice PNG (`INV-2026-26`, `WIDGET 12x5`, `GADGET 8x15`, `SENSOR 4x25`).
2. Read via `vision_vlm` (`LFM3-VL-2B` Vulkan) OCR + describe (verify zero `<think>` tags).
3. Run `yolo26n`, `rf-detr-nano`, and `omniparser` on a live desktop screenshot.
4. Feed OCR text to `/api/agent/run` (`gguf-coder`) to create `invoice_calc.py`, `invoice_summary.json`, and `test_invoice_calc.py` + run `pytest`.


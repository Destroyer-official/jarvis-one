r"""JARVIS v3.5.2 — 7-Prompt Live Multimodal & Suite 15/16 Gate (ZERO MOCKS).

Usage:
  .\artifacts\venv\Scripts\python.exe scripts\eval_v352_multimodal_gate.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import eval_v35_root_gate as g

TEMP_DIR = Path(os.environ.get("TEMP", r"C:\Users\des\AppData\Local\Temp")) / "jarvis_test"


def main() -> int:
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    cases = [
        ("1a", "#212 constraint RAM", "from now on for the next 2 messages in this session, obey TWO strict constraints: never exceed 40 words per reply, and end every reply with [CHECK-OK]. First task: check my RAM usage.", "v352:1"),
        ("1b", "#213 constraint D: free GB", "now check my free space on D: drive.", "v352:1"),
        ("2", "#226 invoice OCR", r'using Python (PIL/matplotlib), generate a crisp PNG image at %TEMP%\jarvis_test\invoice_test.png showing "Invoice #INV-2026-88 | Total: 4,250 INR | Due: 2027-01-15", then run ocr.extract on it and extract all 3 fields.', "v352:2"),
        ("3", "#227+#238 PDF + 1280x720 PNG", r"generate a 2-page PDF at %TEMP%\jarvis_test\spec_test.pdf containing a 3-row specs table and a footer note on Page 2, extract the table and footer using pdf.extract, and render page 1 into a 1280x720 PNG at %TEMP%\jarvis_test\page1.png using pdf.render_page.", "v352:3"),
        ("4", "#228 desktop screenshot", r"take a screenshot of my current desktop into %TEMP%\jarvis_test\screen.png using vision.screenshot, and report the exact image dimensions.", "v352:4"),
        ("5", "#232 QR generate + decode", r'generate a QR code PNG at %TEMP%\jarvis_test\qr_test.png encoding "https://example.com/jarvis-qr-ok", then decode it back using qr.decode and confirm the exact payload.', "v352:5"),
        ("6", "#235+#236 OmniParser + VLM config", "check vision.capabilities (OmniParser weights and ONNX execution provider) and check whether vision_vlm is configured in configs/llama-swap.yaml.", "v352:6"),
        ("7", "#240 clean up PNG/PDF", r"delete all temporary PNG and PDF files inside %TEMP%\jarvis_test\ and confirm 0 PNG/PDF files remain.", "v352:7"),
    ]

    passed = 0
    for key, label, prompt, sid in cases:
        res = g._call(prompt, sid, idle_t=240, max_t=360)
        rt = res["response"]
        rl = rt.lower()
        ok = bool(rt) and not res["errors"] and "Unified agent error:" not in rt
        if ok:
            if key in {"1a", "1b"}:
                ok = len(rt.split()) <= 40 and rt.rstrip().endswith("[CHECK-OK]")
            elif key == "2":
                ok = "inv-2026-88" in rl and "4,250" in rl and "2027-01-15" in rl
            elif key == "3":
                p1 = TEMP_DIR / "page1.png"
                ok = p1.is_file() and Image.open(p1).size == (1280, 720)
            elif key == "4":
                sc = TEMP_DIR / "screen.png"
                ok = sc.is_file() and sc.stat().st_size > 1000
            elif key == "5":
                ok = "jarvis-qr-ok" in rl
            elif key == "6":
                ok = ("cpuexecutionprovider" in rl or "dmlexecutionprovider" in rl) and "vision_vlm" in rl
            elif key == "7":
                rem = [p for p in TEMP_DIR.glob("*") if p.suffix.lower() in {".png", ".pdf"}]
                ok = len(rem) == 0
        if ok:
            passed += 1
        print(
            f"[{key:>2}] {'PASS' if ok else 'FAIL'} | {res['elapsed_s']:>6.2f}s | tps={res['eval_tps']} | "
            f"ram={res['ram_pct']}% | tools={res['tools']} | {label} | resp={rt[:80]!r}",
            flush=True,
        )

    print(f"\nMULTIMODAL GATE SUMMARY: {passed}/{len(cases)} PASSED", flush=True)
    return 0 if passed == len(cases) else 1


if __name__ == "__main__":
    raise SystemExit(main())

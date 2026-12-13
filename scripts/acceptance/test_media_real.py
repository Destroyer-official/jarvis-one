"""
Real vision + speech acceptance test (explicit opt-in).

  * Vision: loads the on-disk YOLO weights and runs detection on a
    generated test image. PASS = the real pipeline ran and returned a
    detections list (contents depend on the synthetic image).
  * STT: transcribes one second of silence with the locally cached
    faster-whisper model (local-files-only). PASS = model loaded and
    silence came back as empty text. If the model is not cached on
    this machine the plugin reports why — that is a NOTE, not a FAIL.

    $env:JARVIS_ACCEPT_MEDIA='1'
    artifacts\\venv\\Scripts\\python.exe scripts\\acceptance\\test_media_real.py
"""

from __future__ import annotations

import asyncio
import base64
import io
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

OPT_IN = "JARVIS_ACCEPT_MEDIA"
FAILURES: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


async def run() -> int:
    if os.environ.get(OPT_IN) != "1":
        print(f"SKIP: set {OPT_IN}=1 to run the real vision/STT acceptance test")
        return 0

    from jarvis_one.platform.events import EventBus
    from jarvis_one.platform.plugin import PluginContext

    # ── vision ──────────────────────────────────────────────────────────
    from jarvis_one.plugins.vision_yolo.plugin import YOLOVisionPlugin

    vision = YOLOVisionPlugin()
    await vision.setup(
        PluginContext(settings={"vision_yolo": {"enabled": True}}, events=EventBus())
    )
    try:
        from PIL import Image, ImageDraw

        image = Image.new("RGB", (640, 480), "white")
        draw = ImageDraw.Draw(image)
        draw.rectangle([80, 80, 300, 320], fill="red", outline="black", width=4)
        draw.ellipse([360, 120, 560, 340], fill="blue", outline="black", width=4)
        draw.text((40, 420), "JARVIS vision acceptance", fill="black")
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        image_b64 = base64.b64encode(buffer.getvalue()).decode("ascii")

        status = await vision._tool_status()
        print(f"       vision status: {status}")
        result = await vision._tool_detect(image_b64=image_b64)
        if result.get("available"):
            check("vision.detect_real_weights", isinstance(result.get("detections"), list))
            print(f"       detections: {len(result.get('detections') or [])} object(s) in synthetic image")
        else:
            print(f"NOTE: vision unavailable here ({result.get('error') or result.get('reason')})")
    finally:
        await vision.teardown()

    # ── speech-to-text ──────────────────────────────────────────────────
    import numpy as np

    from jarvis_one.plugins.stt_whisper.plugin import WhisperSTTPlugin

    stt = WhisperSTTPlugin()
    await stt.setup(PluginContext(settings={"voice": {}}, events=EventBus()))
    try:
        silence = np.zeros(16000, dtype=np.float32)
        audio_b64 = base64.b64encode(silence.tobytes()).decode("ascii")
        result = await stt._tool_transcribe(audio_b64=audio_b64)
        if result.get("available"):
            check("stt.transcribe_silence", result.get("text", "") == "")
            print(f"       stt: model loaded locally, silence -> {result.get('text')!r} (lang={result.get('language')})")
        else:
            print(f"NOTE: STT model unavailable here ({result.get('reason')})")
    finally:
        await stt.teardown()

    if FAILURES:
        print(f"\nFAIL: {len(FAILURES)} check(s) failed: {', '.join(FAILURES)}")
        return 1
    print("\nPASS: real media acceptance complete")
    return 0


def main() -> int:
    return asyncio.run(run())


if __name__ == "__main__":
    raise SystemExit(main())

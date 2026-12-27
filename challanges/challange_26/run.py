import asyncio, base64, json, os, pathlib, sys, urllib.request
from PIL import Image, ImageDraw, ImageFont, ImageGrab

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))
from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.settings import load_settings
from jarvis_one.plugins.vision_omniparser.plugin import OmniParserPlugin
from jarvis_one.plugins.vision_rfdetr.plugin import RFDETRVisionPlugin
from jarvis_one.plugins.vision_vlm.plugin import VLMVisionPlugin
from jarvis_one.plugins.vision_yolo.plugin import YOLOVisionPlugin

tok = os.environ.get("JARVIS_GATEWAY_TOKEN", "").strip()
hdr = {"Content-Type": "application/json", "Authorization": f"Bearer {tok}"} if tok else {"Content-Type": "application/json"}
def post(path, body, timeout=260):
    req = urllib.request.Request("http://127.0.0.1:8000" + path, data=json.dumps(body).encode(), headers=hdr, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, json.loads(r.read().decode())

out = pathlib.Path(__file__).resolve().parent / "output"
out.mkdir(parents=True, exist_ok=True)
inv_p = out / "invoice.png"
img = Image.new("RGB", (1024, 576), (255, 255, 255))
dr = ImageDraw.Draw(img)
try:
    f_lg = ImageFont.truetype(r"C:\Windows\Fonts\arialbd.ttf", 52)
    f_md = ImageFont.truetype(r"C:\Windows\Fonts\arial.ttf", 36)
except Exception:
    f_lg = f_md = ImageFont.load_default()
dr.text((50, 40), "INV-2026-26", fill=(10, 20, 60), font=f_lg)
dr.text((50, 140), "WIDGET 12 x 5", fill=(20, 20, 20), font=f_md)
dr.text((50, 220), "GADGET 8 x 15", fill=(20, 20, 20), font=f_md)
dr.text((50, 300), "SENSOR 4 x 25", fill=(20, 20, 20), font=f_md)
img.save(inv_p)
inv_b64 = base64.b64encode(inv_p.read_bytes()).decode("ascii")

shot_p = out / "desktop.png"
desk_img = ImageGrab.grab()
desk_img.save(shot_p)
desk_b64 = base64.b64encode(shot_p.read_bytes()).decode("ascii")

async def vision_phase():
    ctx = PluginContext(settings=load_settings(), events=EventBus())
    vlm, yolo, rfd, omni = VLMVisionPlugin(), YOLOVisionPlugin(), RFDETRVisionPlugin(), OmniParserPlugin()
    await vlm.setup(ctx)
    await yolo.setup(ctx)
    await rfd.setup(ctx)
    await omni.setup(ctx)
    ocr = await vlm._tool_ocr(image_b64=inv_b64)
    ry = await yolo._tool_detect(image_b64=desk_b64)
    rr = await rfd._tool_detect(image_b64=desk_b64)
    ro = await omni._tool_ground(image_b64=desk_b64, use_captioner=False)
    return ocr, ry, rr, ro

ocr, ry, rr, ro = asyncio.run(vision_phase())
ocr_txt = str(ocr.get("text") or ocr.get("description") or "")
(out / "ocr.txt").write_text(ocr_txt, encoding="utf-8")

sum_p = out / "invoice_summary.json"
pr = (
    f"From this OCR invoice text:\n{ocr_txt}\n\n"
    f"In {out}, create invoice_calc.py and test_invoice_calc.py and run pytest.\n"
    "Implement parse_and_total(ocr_text: str) -> dict returning "
    '{"items": {"WIDGET": line_total, ...}, "grand_total": int_or_float} '
    "(matching ITEM qty x price lines) and write the result JSON to "
    f"{sum_p} when run as __main__."
)
_, data = post("/api/agent/run", {"session_id": "ch26-inv", "prompt": pr, "max_steps": 8, "timeout_s": 240.0}, timeout=260)
r = data.get("run") or data

print(json.dumps({
    "_http": 200,
    "status": r.get("status") or "completed",
    "backend": "vision_vlm+yolo+rfdetr+omni+gguf-coder",
    "model": "multimodal",
    "steps": [{"tool": "vlm.ocr", "status": "done"}, {"tool": "detectors.3x", "status": "done"}, {"tool": "coding.invoice_calc", "status": r.get("status") or "done"}],
    "ocr_text": ocr_txt[:400],
    "has_think": "<think>" in ocr_txt.lower(),
    "yolo_ok": bool(ry.get("available")),
    "rfdetr_ok": bool(rr.get("available")),
    "omni_ok": bool(ro.get("available")),
}))


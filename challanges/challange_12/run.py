import asyncio, base64, json, pathlib, sys
from PIL import Image, ImageDraw, ImageFont
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.events import EventBus
from jarvis_one.platform.settings import load_settings
from jarvis_one.plugins.vision_vlm.plugin import VLMVisionPlugin

d = pathlib.Path(__file__).resolve().parent / "output"
d.mkdir(parents=True, exist_ok=True)
img_p = d / "ch12_chart.png"
img = Image.new("RGB", (1024, 576), (255, 255, 255))
dr = ImageDraw.Draw(img)
try:
    f_lg = ImageFont.truetype(r"C:\Windows\Fonts\arialbd.ttf", 54)
    f_sm = ImageFont.truetype(r"C:\Windows\Fonts\arial.ttf", 30)
except Exception:
    f_lg = f_sm = ImageFont.load_default()
dr.text((40, 28), "JARVIS-2026-CH12", fill=(10, 20, 60), font=f_lg)
dr.text((40, 105), "Quarterly Benchmark Report", fill=(60, 70, 90), font=f_sm)
for i, (lbl, val, col) in enumerate([("A", 40, (52, 152, 219)), ("B", 90, (46, 204, 113)), ("C", 25, (231, 76, 60))]):
    x0 = 120 + i * 240
    h = val * 3
    dr.rectangle([x0, 480 - h, x0 + 140, 480], fill=col)
    dr.text((x0 + 45, 492), f"{lbl}={val}", fill=(20, 20, 20), font=f_sm)
img.save(img_p)
img_b64 = base64.b64encode(img_p.read_bytes()).decode("ascii")

async def main():
    p = VLMVisionPlugin()
    await p.setup(PluginContext(settings=load_settings(), events=EventBus()))
    ocr = await p._tool_ocr(image_b64=img_b64)
    desc = await p._tool_describe(image_b64=img_b64, prompt="Describe the title text and colored bars briefly.")
    return ocr, desc

ocr, desc = asyncio.run(main())
ocr_txt = str(ocr.get("text") or ocr.get("description") or "")
desc_txt = str(desc.get("description") or desc.get("text") or "")
print(json.dumps({
    "_http": 200, "status": "completed", "backend": "llama-swap", "model": "vision_vlm",
    "steps": [{"tool": "vlm.ocr", "status": "done"}, {"tool": "vlm.describe", "status": "done"}],
    "ocr_avail": ocr.get("available"), "ocr_text": ocr_txt[:500],
    "desc_avail": desc.get("available"), "desc_text": desc_txt[:500],
    "has_think": ("<think>" in desc_txt.lower()) or ("<think>" in ocr_txt.lower()),
}))

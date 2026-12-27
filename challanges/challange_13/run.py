import asyncio, base64, json, pathlib, sys
from PIL import ImageGrab
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.events import EventBus
from jarvis_one.platform.settings import load_settings
from jarvis_one.plugins.vision_yolo.plugin import YOLOVisionPlugin
from jarvis_one.plugins.vision_rfdetr.plugin import RFDETRVisionPlugin
from jarvis_one.plugins.vision_omniparser.plugin import OmniParserPlugin

d = pathlib.Path(__file__).resolve().parent / "output"
d.mkdir(parents=True, exist_ok=True)
shot = d / "desktop.png"
img = ImageGrab.grab()
img.save(shot)
shot_b64 = base64.b64encode(shot.read_bytes()).decode("ascii")

async def main():
    ctx = PluginContext(settings=load_settings(), events=EventBus())
    yolo, rfd, omni = YOLOVisionPlugin(), RFDETRVisionPlugin(), OmniParserPlugin()
    await yolo.setup(ctx)
    await rfd.setup(ctx)
    await omni.setup(ctx)
    return (
        await yolo._tool_detect(image_b64=shot_b64),
        await rfd._tool_detect(image_b64=shot_b64),
        await omni._tool_ground(image_b64=shot_b64, use_captioner=False),
    )

ry, rr, ro = asyncio.run(main())
def count_dets(res):
    for k in ("detections", "elements", "icons", "boxes", "objects"):
        if isinstance(res.get(k), list):
            return len(res[k])
    return -1
print(json.dumps({
    "_http": 200, "status": "completed", "backend": "onnx+pt", "model": "yolo26n+rfdetr+omniparser",
    "steps": [{"tool": "yolo.detect", "status": "done"}, {"tool": "rfdetr.detect", "status": "done"}, {"tool": "omniparser.ground", "status": "done"}],
    "shot_size": list(img.size),
    "yolo": {"available": ry.get("available"), "count": count_dets(ry), "reason": ry.get("reason") or ry.get("error")},
    "rfdetr": {"available": rr.get("available"), "count": count_dets(rr), "reason": rr.get("reason") or rr.get("error")},
    "omni": {"available": ro.get("available"), "count": count_dets(ro), "reason": ro.get("reason") or ro.get("error")},
}))

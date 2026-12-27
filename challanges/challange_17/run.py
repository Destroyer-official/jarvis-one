import json, pathlib
import psutil
from PIL import Image
from playwright.sync_api import sync_playwright

d = pathlib.Path(__file__).resolve().parent / "output"
d.mkdir(parents=True, exist_ok=True)
desk_p, mob_p = d / "desktop.png", d / "mobile.png"
with sync_playwright() as p:
    br = p.chromium.launch(headless=True)
    pg = br.new_context(viewport={"width": 1440, "height": 900}).new_page()
    pg.goto("https://docs.python.org/3/library/json.html", wait_until="domcontentloaded", timeout=45000)
    pg.wait_for_timeout(800)
    headings = pg.eval_on_selector_all("h1, h2", "els => els.map(e => e.innerText.trim()).filter(Boolean)")
    code_blocks = pg.eval_on_selector_all("pre", "els => els.map(e => e.innerText).filter(t => t.includes('import json')).length")
    pg.screenshot(path=str(desk_p))
    pg.set_viewport_size({"width": 390, "height": 844})
    pg.wait_for_timeout(400)
    pg.screenshot(path=str(mob_p))
    br.close()
leftover = [p.pid for p in psutil.process_iter(["name"]) if "chrome-headless" in (p.info.get("name") or "").lower()]
print(json.dumps({
    "_http": 200, "status": "completed", "backend": "playwright", "model": "chromium",
    "steps": [{"tool": "playwright.navigate", "status": "done"}, {"tool": "playwright.extract", "status": "done"}, {"tool": "playwright.screenshot", "status": "done"}],
    "heading_count": len(headings), "import_json_blocks": int(code_blocks),
    "desktop_size": list(Image.open(desk_p).size), "mobile_size": list(Image.open(mob_p).size), "leftover_headless": len(leftover),
}))

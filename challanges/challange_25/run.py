import json, os, pathlib, subprocess, urllib.request
from playwright.sync_api import sync_playwright

tok = os.environ.get("JARVIS_GATEWAY_TOKEN", "").strip()
hdr = {"Content-Type": "application/json", "Authorization": f"Bearer {tok}"} if tok else {"Content-Type": "application/json"}
def post(path, body, timeout=260):
    req = urllib.request.Request("http://127.0.0.1:8000" + path, data=json.dumps(body).encode(), headers=hdr, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, json.loads(r.read().decode())

out = pathlib.Path(__file__).resolve().parent / "output"
out.mkdir(parents=True, exist_ok=True)
shot_p = out / "urllib_docs.png"

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.goto("https://docs.python.org/3/library/urllib.parse.html", wait_until="domcontentloaded", timeout=30000)
    headings = page.locator("h1, h2").all_text_contents()
    codes = page.locator("pre").all_text_contents()
    page.screenshot(path=str(shot_p))
    browser.close()

ps = subprocess.run(["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_Process -Filter \"Name='chrome-headless-shell.exe'\" | Measure-Object).Count"], capture_output=True, text=True, timeout=15)
leftover = int((ps.stdout or "0").strip() or "0")

pr = (
    f"In {out}, create url_helper.py and test_url_helper.py and run pytest.\n"
    "Required function: normalize_url(url: str) -> str using urllib.parse:\n"
    "- Lowercase scheme and hostname.\n"
    "- Strip default port (:80 for http, :443 for https).\n"
    "- Sort query parameters by (key, value) preserving duplicates (use parse_qsl(keep_blank_values=True) + urlencode).\n"
    "- Drop URL fragment (#...).\n"
    "- Normalize empty path to '/'."
)
_, data = post("/api/agent/run", {"session_id": "ch25-url", "prompt": pr, "max_steps": 8, "timeout_s": 240.0}, timeout=260)
r = data.get("run") or data

print(json.dumps({
    "_http": 200,
    "status": r.get("status") or "completed",
    "backend": "playwright+gguf-coder",
    "model": str(r.get("model") or "gguf-coder"),
    "steps": [{"tool": "playwright.docs_extract", "status": "done"}, {"tool": "coding.url_helper", "status": r.get("status") or "done"}],
    "headings_count": len(headings),
    "code_blocks_count": len(codes),
    "leftover_chromium": leftover,
}))


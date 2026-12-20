"""Exercise the built dashboard in a disposable loopback server and Chrome profile."""
import os
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from playwright.sync_api import sync_playwright


def check_dashboard():
    dist = Path(__file__).resolve().parents[1] / "apps/web/dist"
    assert (dist / "index.html").is_file(), "Build apps/web first"
    handler = partial(SimpleHTTPRequestHandler, directory=str(dist))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server, sync_playwright() as driver:
        Thread(target=server.serve_forever, daemon=True).start()
        browser = driver.chromium.launch(channel=os.getenv("JARVIS_BROWSER_CHANNEL", "chrome"), headless=True)
        errors = []
        try:
            for width in (390, 1366):
                page = browser.new_page(viewport={"width": width, "height": 800})
                page.set_default_timeout(10000)
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
                page.on("response", lambda res: errors.append(res.url) if res.status >= 400 else None)
                page.goto(f"http://127.0.0.1:{server.server_port}/")
                search = page.get_by_role("searchbox", name="Search catalog")
                records = page.locator('[aria-label^="Open record "]')
                search.wait_for()
                assert records.count() == 12
                first_id = records.first.get_attribute("aria-label").removeprefix("Open record ")
                page.get_by_role("button", name="Show more records").click()
                assert records.count() == 24
                search.fill("no_such_record_12345")
                assert records.count() == 0
                search.fill(first_id)
                records.first.press("Enter")
                page.get_by_role("dialog").wait_for()
                page.keyboard.press("Escape")
                page.get_by_role("dialog").wait_for(state="hidden")
                page.get_by_role("button", name="Clear", exact=True).click()
                assert records.count() == 12
                page.get_by_role("button", name="ACCESS PRINCIPAL INVESTIGATION").click()
                page.locator("article h1").filter(has_text="Anytime-Valid").first.wait_for()
                page.keyboard.press("Escape")
                page.get_by_role("button", name="ANALYZE CAUSAL ARCHITECTURE").click()
                page.get_by_role("button", name="Back to research library").first.click()
                page.get_by_role("button", name="ACCESS PRINCIPAL INVESTIGATION").wait_for()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
                page.close()
            assert not errors, errors
        finally:
            browser.close()
            server.shutdown()


if __name__ == "__main__":
    check_dashboard()

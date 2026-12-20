"""Run against an already-started local JARVIS gateway, without sending commands."""
import os
import sys
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright

with sync_playwright() as driver:
    browser = driver.chromium.launch(channel=os.getenv("JARVIS_BROWSER_CHANNEL", "chrome"), headless=True)
    errors = []
    token = os.environ.get("JARVIS_TEST_TOKEN")
    origin = urlsplit(sys.argv[1])
    if origin.hostname != "127.0.0.1" or origin.scheme != "http":
        raise ValueError("Use a loopback test gateway")
    for width in (320, 390, 768, 1024, 1200, 1440):
        page = browser.new_page(viewport={"width": width, "height": 850}, reduced_motion="reduce")
        if token and width != 390:
            page.goto(sys.argv[1] + "/ui/styles.css")
            page.evaluate("(value) => localStorage.setItem('jarvis.gateway_token', value)", token)
            page.on("response", lambda r: errors.append((r.status, r.url.split("?")[0]))
                    if r.status >= 400 and "/api/" in r.url else None)
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(sys.argv[1], wait_until="domcontentloaded")
        if token and width == 390:
            page.locator("#auth-banner").wait_for()
            page.locator("#token-input").fill("invalid-test-credential")
            page.locator("#auth-form [type=submit]").click()
            page.locator("#auth-error").wait_for()
            assert page.evaluate("localStorage.getItem('jarvis.gateway_token')") is None
            page.locator("#token-input").fill(token)
            page.locator("#auth-form [type=submit]").click()
            page.locator("#auth-banner").wait_for(state="hidden")
        if token:
            page.wait_for_function("""document.querySelector("#ws-status").textContent.includes("WS LIVE")""", timeout=10000)
        buttons = page.locator("button[data-view]")
        assert buttons.count() >= 7
        for button in buttons.all():
            name = button.get_attribute("data-view")
            button.click(timeout=5000)
            assert page.locator(f"#view-{name}.active").is_visible(), name
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (width, name)
            if width <= 1100:
                assert button.bounding_box()["width"] < width / 2, (width, name)
            assert page.locator(".active .card-head h2").evaluate_all(
                "els => els.every(el => el.scrollWidth <= el.clientWidth + 1)"
            ), (width, name)
            if name == "ops":
                assert page.locator(".ops-grid > .col-stack").last.is_visible(), width
            if name == "terminal":
                assert page.locator("#term-form").evaluate("""form => {
                    const card = form.closest('.hud-card').getBoundingClientRect();
                    const rect = form.getBoundingClientRect();
                    return rect.bottom <= card.bottom && rect.right <= card.right;
                }"""), width
        if token and width == 390:
            page.locator("#token-btn").click()
            page.locator("#forget-token").click()
            page.locator("#auth-banner").wait_for()
            assert page.evaluate("localStorage.getItem('jarvis.gateway_token')") is None
        page.close()
    browser.close()
    assert not errors, errors

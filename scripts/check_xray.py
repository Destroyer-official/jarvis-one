"""Exercise the WhatsApp inspector with local fixture envelopes and real agent events."""
import os
import uuid

from playwright.sync_api import sync_playwright

origin = "http://127.0.0.1:8000"
with sync_playwright() as driver:
    browser = driver.chromium.launch(channel="chrome")
    page = browser.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(origin + "/ui/styles.css")
    page.evaluate("token => localStorage.setItem('jarvis.gateway_token', token)", os.environ["JARVIS_GATEWAY_TOKEN"])
    history = {"items": [{"message": "previous exchange", "sent_at": "2026-01-01T00:00:00Z",
                          "session_id": "fixture", "reply": "older reply"}], "pending": []}
    page.route("**/api/whatsapp/trace?*", lambda route: route.fulfill(json=history))
    page.goto(origin)
    page.locator('[data-view="whatsapp"]').first.click()
    page.wait_for_function("document.querySelector('#ws-status').textContent.includes('WS LIVE')")
    panel = page.locator("#wa-xray-body")
    panel.get_by_text("older reply").wait_for(timeout=10000)
    history["items"].insert(0, {"message": "uninstall Example", "session_id": "fixture",
        "sent_at": "2026-01-02T00:00:00Z", "outcome": "ok", "reply": "Process list",
        "run": {"status": "completed", "steps": [{"id": 1, "tool": "system.processes", "status": "done"}]}})
    page.evaluate("loadWhatsAppTrace()")
    assert page.locator("#xray-status").inner_text() == "UNVERIFIED"
    incoming = {"message": "Check disk space", "session_id": "xray-test-" + uuid.uuid4().hex[:10],
                "sent_at": page.evaluate("new Date().toISOString()")}
    history["pending"] = [incoming]

    def emit(topic, data):
        page.evaluate("""msg => state.eventsWs.dispatchEvent(
            new MessageEvent('message', {data: JSON.stringify(msg)}))""", {"type": topic, "data": data})

    emit("whatsapp.received", incoming)
    assert "Check disk space" in panel.inner_text()
    page.wait_for_function("document.querySelector('#xray-status').textContent.includes('1s')", timeout=4000)
    page.evaluate("loadWhatsAppTrace()")
    assert page.locator("#wa-chat-list .live-pending").count() == 1
    result = page.evaluate("""item => api('/api/agent/run', {
      method:'POST', body:JSON.stringify({prompt:item.message, session_id:item.session_id})
    })""", incoming)
    panel.locator(".step-row.done").wait_for(timeout=7000)
    assert "system.disks" in panel.inner_text()
    assert "Checking request type" in panel.inner_text()
    assert "No explicit <think>" not in panel.inner_text()
    assert result["run_id"] in page.locator("#xray-run-id").inner_text()
    done = dict(incoming, outcome="ok", run_id=result["run_id"], reply="verified final reply")
    history["pending"] = []
    history["items"].insert(0, dict(done, run=result))
    emit("whatsapp.inbound", done)
    panel.get_by_text("verified final reply", exact=True).wait_for(timeout=5000)
    assert not page.locator("#wa-chat-list .live-pending").count()
    page.locator("#wa-chat-list .wa-item").last.click()
    page.evaluate("loadWhatsAppTrace()")
    assert "older reply" in panel.inner_text()
    assert not errors, errors
    browser.close()
    print("X-Ray live events, timer, step, completion and history passed")

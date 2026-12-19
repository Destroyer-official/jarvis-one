"""The kernel-served web console (backend picker + chat)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from jarvis_one.gateway.app import app

client = TestClient(app)


def test_root_serves_the_console():
    response = client.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "JARVIS ONE Console" in response.text
    assert "/ui/app.js" in response.text


def test_static_assets_are_served():
    script = client.get("/ui/app.js")
    styles = client.get("/ui/styles.css")
    assert script.status_code == 200
    assert "loadModels" in script.text
    assert styles.status_code == 200
    assert "--accent" in styles.text


def test_python_files_are_not_exposed_under_ui():
    assert client.get("/ui/__init__.py").status_code == 404


def test_console_uses_the_model_and_chat_endpoints():
    script = client.get("/ui/app.js").text
    assert "/api/models/backends" in script
    assert "/api/chat" in script
    assert "degraded_reason" in script
    assert "/api/security/status" in script
    assert 'method: "POST"' in script
    assert "/api/system/info" in script
    assert "/api/schedules" in script


def test_hud_views_and_observability_endpoints():
    html = client.get("/").text
    assert "arc-core" in html
    assert "wa-xray-body" in html
    assert "event-stream-list" in html
    assert "approval-banner" in html
    assert "KILL ALL" in html

    script = client.get("/ui/app.js").text
    assert "/api/events/recent" in script
    assert "/api/whatsapp/trace" in script
    assert "/api/audit/recent" in script
    assert "/api/agent/approve" in script

    ev = client.get("/api/events/recent?limit=10")
    assert ev.status_code == 200 and "events" in ev.json()

    wa = client.get("/api/whatsapp/trace?limit=10")
    assert wa.status_code == 200 and "items" in wa.json()

    aud = client.get("/api/audit/recent?limit=10")
    assert aud.status_code == 200
    body = aud.json()
    assert "execution" in body and "system" in body

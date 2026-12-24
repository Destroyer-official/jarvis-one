"""Gateway lifespan smoke: real state, lazy plugins, honest chat."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from jarvis_one.gateway.app import app

pytestmark = [pytest.mark.integration, pytest.mark.slow]


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as test_client:
        yield test_client


def test_health_reports_kernel_and_memory(client):
    response = client.get("/api/health", headers={"X-Request-ID": "prod-check-1"})
    assert response.status_code == 200
    assert response.headers.get("X-Request-ID") == "prod-check-1"
    assert response.headers.get("X-Process-Time-Ms") is not None
    payload = response.json()
    assert payload["ok"] is True
    assert "memory" in payload
    assert "archival_vector" in payload["memory"]
    assert "gpu_offload_supported" in payload
    assert "models" in payload


def test_ready_and_metrics_endpoints(client):
    ready = client.get("/api/ready")
    assert ready.status_code == 200
    rpayload = ready.json()
    assert rpayload["ready"] is True
    assert rpayload["integrated"] is True

    metrics = client.get("/api/metrics")
    assert metrics.status_code == 200
    mpayload = metrics.json()
    assert mpayload["requests_total"] >= 1
    assert "uptime_seconds" in mpayload
    assert "avg_latency_ms" in mpayload


def test_status_reports_modules(client):
    response = client.get("/api/status")
    assert response.status_code == 200
    payload = response.json()
    assert payload["modules"]["total"] > 0
    assert isinstance(payload["failed"], list)


def test_plugins_include_the_new_deep_research_plugin(client):
    response = client.get("/api/plugins")
    assert response.status_code == 200
    names = {entry["name"] for entry in response.json() if entry["kind"] == "plugin"}
    assert "research_deep" in names
    assert "model_backends" in names


def test_models_backends_share_the_kernel_router(client):
    response = client.get("/api/models/backends")
    assert response.status_code == 200
    payload = response.json()
    assert payload["routing"]["mode"] == "kernel-router"
    assert payload["routing"]["preference"]
    assert isinstance(payload["backends"], list)


def test_chat_returns_a_body_and_availability(client):
    response = client.post(
        "/api/chat",
        json={"session_id": "lifespan", "message": "say hello", "max_tokens": 32},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["session_id"] == "lifespan"
    assert payload["response"]
    assert isinstance(payload["available"], bool)
    if not payload["available"]:
        assert payload["degraded_reason"]


def test_security_status_is_available_and_gated(client):
    response = client.post("/api/security/status", json={"probe": False})
    assert response.status_code == 200
    payload = response.json()
    assert payload["require_approval"] is True
    assert payload["allow_active"] is False


def test_automation_status_is_safe_by_default(client):
    response = client.get("/api/automation/status")
    assert response.status_code == 200
    payload = response.json()
    assert payload["enabled"] is False
    assert payload["armed"] is False


def test_deep_research_is_disabled_by_default(client):
    status = client.get("/api/research/deep/status")
    assert status.status_code == 200
    assert status.json()["enabled"] is False

    run = client.post(
        "/api/research/deep",
        json={"topic": "quantum computing", "approved": True},
    )
    assert run.status_code == 200
    assert run.json()["decision"] == "disabled"


def test_system_info_and_processes(client):
    info = client.get("/api/system/info")
    assert info.status_code == 200
    payload = info.json()
    assert payload["available"] is True
    assert payload["os"]

    processes = client.get("/api/system/processes?limit=3")
    assert processes.status_code == 200
    body = processes.json()
    assert body["available"] is True
    assert len(body["processes"]) <= 3

    user = client.get("/api/system/user")
    assert user.status_code == 200
    assert user.json()["username"]


def test_system_actions_are_gated_by_default(client):
    clipboard = client.post("/api/system/clipboard/read", json={"approved": True})
    assert clipboard.status_code == 200
    assert clipboard.json()["allowed"] is False
    assert clipboard.json()["decision"] == "disabled"

    shell = client.post(
        "/api/system/shell",
        json={"argv": ["echo", "hi"], "approved": True},
    )
    assert shell.status_code == 200
    assert shell.json()["decision"] == "disabled"


def test_power_dry_run_returns_a_plan(client):
    response = client.post(
        "/api/system/power",
        json={"action": "sleep", "dry_run": True},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["decision"] == "dry_run"
    assert payload["argv"]


def test_schedules_list_and_create_gate(client):
    listing = client.get("/api/schedules")
    assert listing.status_code == 200
    payload = listing.json()
    assert payload["enabled"] is False
    assert isinstance(payload["jobs"], list)

    created = client.post(
        "/api/schedules",
        json={
            "name": "probe",
            "tool": "system.info",
            "schedule": {"kind": "interval", "seconds": 3600},
            "approved": True,
        },
    )
    assert created.status_code == 200
    assert created.json()["decision"] == "disabled"


def test_system_inventory_views(client):
    search = client.get("/api/system/files/search?folder=documents&query=jarvis")
    assert search.status_code == 200
    assert "files" in search.json()

    startup = client.get("/api/system/startup-items")
    assert startup.status_code == 200
    assert isinstance(startup.json()["items"], list)

    logs = client.get("/api/system/logs")
    assert logs.status_code == 200
    assert logs.json()["available"] is False  # no file name supplied
    assert isinstance(logs.json()["files"], list)

    appearance = client.get("/api/system/appearance")
    assert appearance.status_code == 200
    assert appearance.json()["mode"] in {"dark", "light", "unknown"}


def test_system_file_actions_are_gated_by_default(client):
    trashed = client.post(
        "/api/system/files/trash",
        json={"path": "README.md", "approved": True},
    )
    assert trashed.status_code == 200
    assert trashed.json()["decision"] == "disabled"


def test_monitor_and_watcher_status(client):
    monitor = client.get("/api/system/monitor/status")
    assert monitor.status_code == 200
    payload = monitor.json()
    assert payload["enabled"] is False
    assert payload["running"] is False

    watcher = client.get("/api/system/watcher/status")
    assert watcher.status_code == 200
    body = watcher.json()
    assert body["running"] is False
    assert "watchdog_available" in body


def test_gguf_backend_is_registered(client):
    response = client.get("/api/models/backends")
    assert response.status_code == 200
    names = {b["name"]: b for b in response.json()["backends"]}
    assert "gguf-local" in names
    assert names["gguf-local"]["kind"] == "gguf"


def test_system_inventory_round2(client):
    displays = client.get("/api/system/displays")
    assert displays.status_code == 200
    assert "displays" in displays.json()

    connections = client.get("/api/system/connections?state=LISTEN&limit=3")
    assert connections.status_code == 200
    assert "connections" in connections.json()

    defaults = client.get("/api/system/default-apps")
    assert defaults.status_code == 200
    assert "defaults" in defaults.json()

    media = client.post("/api/system/media", json={"action": "next", "approved": True})
    assert media.status_code == 200
    assert media.json()["decision"] == "disabled"  # plugin off by default


def test_forge_audit_and_gates(client):
    audit = client.get("/api/forge/audit")
    assert audit.status_code == 200
    payload = audit.json()
    assert payload["plugin_count"] >= 17
    assert "system_os" in {p["name"] for p in payload["plugins"]}

    created = client.post(
        "/api/forge/create",
        json={"name": "probe_plugin", "approved": True},
    )
    assert created.status_code == 200
    assert created.json()["decision"] == "disabled"  # forge off by default


def test_websocket_ping_and_chat(client):
    with client.websocket_connect("/api/ws/ws-session") as ws:
        ws.send_json({"type": "ping"})
        assert ws.receive_json()["type"] == "pong"

        ws.send_json({"type": "chat", "message": "hello over websocket"})
        reply = ws.receive_json()
        # The WS handler answers immediately from memory context (no model
        # generation on this path); assert the framed reply shape.
        assert reply["type"] == "chat_response"
        assert "WebSocket response received" in reply["response"]

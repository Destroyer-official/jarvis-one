"""Gateway exception contract: handlers map domain errors to JSON.

The app-level handlers in ``jarvis_one.gateway.app`` turn uncaught handler
exceptions into one consistent shape, ``{"detail", "error_type"}``:

* ChatBackendError / ModelRouterError -> 503
* KeyError (unknown plugin tool) -> 503
* ValueError -> 400, signature-mismatch TypeError (kwarg drift) -> 400
* anything else -> 500 with a generic detail (traceback logged, not sent)
* FastAPI's HTTPException / validation handling and the bearer-token gate
  keep their existing behaviour, and StreamingResponse bodies pass through
  untouched.

The failing endpoints below are test-only routes included into the real
app; the existing chat/model routes catch ModelRouterError themselves and
degrade gracefully to a 200, so the *uncaught* paths need direct routes.
Two tests also exercise real routes (vision validation + missing plugin).
"""

from __future__ import annotations

import logging

import pytest
from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

from jarvis_one.gateway import state as gw_state
from jarvis_one.gateway.app import app
from jarvis_one.platform.chat_backends import ChatBackendError
from jarvis_one.platform.model_router import ModelRouterError

# ── test-only routes (registered once on the real app) ──────────────────────

router = APIRouter(prefix="/api/test-errors", tags=["test-errors"])


@router.get("/chat-backend")
async def _chat_backend():
    raise ChatBackendError("ollama unavailable: connection refused")


@router.get("/model-router")
async def _model_router():
    raise ModelRouterError(
        "no chat backend available (nope: unknown backend)",
        attempts=[{"backend": "nope", "error": "unknown backend"}],
    )


@router.get("/unknown-tool")
async def _unknown_tool():
    raise KeyError("vision.detect")


@router.get("/value")
async def _value():
    raise ValueError("image_b64 is not valid base64")


def _strict_handler(prompt: str) -> str:
    return prompt


@router.get("/kwarg-drift")
async def _kwarg_drift():
    # Simulates a forwarding route passing a kwarg the plugin handler does
    # not accept (route/plugin signature drift).
    return _strict_handler(prompt="hi", confidence=0.5)  # type: ignore[call-arg]


@router.get("/internal-type-error")
async def _internal_type_error():
    raise TypeError("internal secret type bug xyzzy")


@router.get("/runtime")
async def _runtime():
    raise RuntimeError("secret database password leakage xyzzy")


@router.get("/ok")
async def _ok():
    return {"ok": True}


@router.get("/stream")
async def _stream():
    async def gen():
        yield "data: one\n\n"
        yield "data: two\n\n"
        yield "data: three\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")


@router.get("/stream-then-fail")
async def _stream_then_fail():
    async def gen():
        yield "data: first\n\n"
        raise RuntimeError("stream secret after start xyzzy")

    return StreamingResponse(gen(), media_type="text/event-stream")


if not any(getattr(r, "path", "") == "/api/test-errors/runtime" for r in app.routes):
    app.include_router(router)


# ── fixtures ────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _no_auth_token(monkeypatch):
    """Keep the token gate open unless a test opts back in."""
    monkeypatch.delenv("JARVIS_GATEWAY_TOKEN", raising=False)
    monkeypatch.delenv("JARVIS__GATEWAY__AUTH_TOKEN", raising=False)
    monkeypatch.setitem(gw_state._state, "settings", {})
    yield


@pytest.fixture(scope="module")
def client():
    # No lifespan: these routes need no gateway state, which keeps the
    # module fast. raise_server_exceptions=False so the generic-500
    # handler's (Starlette-mandated) re-raise becomes a plain response.
    return TestClient(app, raise_server_exceptions=False)


# ── 503: backends / unknown tools ───────────────────────────────────────────


def test_chat_backend_error_is_503_json_contract(client):
    resp = client.get("/api/test-errors/chat-backend")
    assert resp.status_code == 503
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json() == {
        "detail": "ollama unavailable: connection refused",
        "error_type": "ChatBackendError",
    }
    assert "Traceback" not in resp.text


def test_model_router_error_is_503_json_contract(client):
    resp = client.get("/api/test-errors/model-router")
    assert resp.status_code == 503
    body = resp.json()
    assert set(body) == {"detail", "error_type"}
    assert body["error_type"] == "ModelRouterError"
    assert body["detail"] == "no chat backend available (nope: unknown backend)"


def test_key_error_unknown_tool_is_503(client):
    resp = client.get("/api/test-errors/unknown-tool")
    assert resp.status_code == 503
    assert resp.json() == {
        "detail": "unknown tool: vision.detect",
        "error_type": "KeyError",
    }


# ── 400: bad values / kwarg drift ───────────────────────────────────────────


def test_value_error_is_400(client):
    resp = client.get("/api/test-errors/value")
    assert resp.status_code == 400
    assert resp.json() == {
        "detail": "image_b64 is not valid base64",
        "error_type": "ValueError",
    }


def test_signature_mismatch_type_error_is_400(client):
    resp = client.get("/api/test-errors/kwarg-drift")
    assert resp.status_code == 400
    body = resp.json()
    assert set(body) == {"detail", "error_type"}
    assert body["error_type"] == "TypeError"
    assert "unexpected keyword argument" in body["detail"]


# ── 500: generic failures leak nothing, but are logged with traceback ──────


def test_unhandled_exception_is_500_without_leak_and_logs_traceback(client, caplog):
    with caplog.at_level(logging.ERROR, logger="jarvis_one.gateway"):
        resp = client.get("/api/test-errors/runtime")
    assert resp.status_code == 500
    assert resp.json() == {
        "detail": "internal server error",
        "error_type": "RuntimeError",
    }
    # Body carries no internals: no message, no stack, no paths.
    assert "xyzzy" not in resp.text
    assert "secret" not in resp.text
    assert "Traceback" not in resp.text
    assert "test_gateway_errors" not in resp.text
    # Server side got the traceback.
    assert "Traceback" in caplog.text
    assert "xyzzy" in caplog.text
    assert any(
        r.name == "jarvis_one.gateway" and r.levelno == logging.ERROR and r.exc_info
        for r in caplog.records
    )


def test_internal_type_error_is_500_without_leak(client, caplog):
    with caplog.at_level(logging.ERROR, logger="jarvis_one.gateway"):
        resp = client.get("/api/test-errors/internal-type-error")
    assert resp.status_code == 500
    assert resp.json() == {
        "detail": "internal server error",
        "error_type": "TypeError",
    }
    assert "xyzzy" not in resp.text
    assert "Traceback" not in resp.text
    assert "xyzzy" in caplog.text


# ── streaming + success paths are untouched ─────────────────────────────────


def test_streaming_response_is_not_wrapped(client):
    resp = client.get("/api/test-errors/stream")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert resp.text == "data: one\n\ndata: two\n\ndata: three\n\n"


def test_stream_failure_after_start_keeps_partial_body(client):
    # A failure mid-stream cannot be replaced by JSON: the partial SSE body
    # already sent stays, and no error JSON is appended to it.
    resp = client.get("/api/test-errors/stream-then-fail")
    assert resp.status_code == 200
    assert resp.text == "data: first\n\n"
    assert "xyzzy" not in resp.text
    assert "detail" not in resp.text


def test_successful_response_unchanged(client):
    resp = client.get("/api/test-errors/ok")
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}


# ── existing routes: validation + HTTPException behaviour preserved ────────


def test_existing_vision_route_malformed_payload_is_422_not_500(client):
    resp = client.post("/api/vision/detect", json={})
    assert resp.status_code == 422
    body = resp.json()
    assert "detail" in body  # FastAPI validation shape, unchanged
    assert "image_b64" in resp.text
    assert "Traceback" not in resp.text


def test_existing_vision_route_missing_plugin_keeps_503_detail(client, monkeypatch):
    monkeypatch.setitem(gw_state._state, "plugin_registry", None)
    resp = client.post("/api/vision/detect", json={"image_b64": "aGVsbG8="})
    assert resp.status_code == 503
    # Pre-existing HTTPException contract is preserved verbatim.
    assert resp.json() == {"detail": "Vision plugin not available"}


# ── 401 gate: still first, handler never runs ───────────────────────────────


def test_unauthorized_request_never_reaches_failing_handler(client, monkeypatch):
    monkeypatch.setenv("JARVIS_GATEWAY_TOKEN", "test-token-1234567890abcdef")
    resp = client.get("/api/test-errors/runtime")
    assert resp.status_code == 401
    assert resp.headers.get("www-authenticate") == "Bearer"
    assert resp.json() == {"detail": "unauthorized: valid bearer token required"}
    assert "xyzzy" not in resp.text
    assert client.get(
        "/api/test-errors/runtime",
        headers={"Authorization": "Bearer wrong"},
    ).status_code == 401

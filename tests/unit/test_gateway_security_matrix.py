"""Gateway security matrix: Host x token x path x Origin interactions.

Adversarial audit of the layered gateway guards (real lifespan via
TestClient(app)), pinning the documented behavior and the interactions
between layers:

* TrustedHostMiddleware is outermost (added last): an evil Host is 400
  "Invalid host header" before the token gate and before CORS, for HTTP
  *and* WebSocket handshakes, with or without a valid token — including
  CORS preflights, which therefore never reach CORSMiddleware.
* Bearer-token gate (only when a token is configured): /api/* except
  /api/health, plus every schema/docs surface (/openapi.json, /docs,
  /redoc, /docs/oauth2-redirect, incl. trailing-slash variants) require
  the token (401 + WWW-Authenticate: Bearer). The console (/), static
  assets (/ui/*) and /api/health stay open. OPTIONS is exempt (preflight
  reaches CORS; a non-preflight OPTIONS reaches the router and 405s).
  /redoc and /docs/oauth2-redirect returning 200 with no token while
  /docs 401'd was the one real bypass found by this audit — fixed in
  app.py and pinned here as a regression test.
* CORS: preflight from a non-loopback Origin is 400 "Disallowed CORS
  origin" with no ACAO header (userinfo/suffix/https/null origins all
  fail the loopback regex); loopback origins get ACAO. A foreign-Origin
  simple GET still reaches read handlers when no token is configured
  (browser cannot read the response: no ACAO), but a foreign simple
  POST cannot execute JSON handlers: FastAPI rejects the text/plain
  body with 422 before the handler runs (and the token gate 401s even
  earlier when a token is set). 401 responses carry no
  ACAO because the token gate wraps CORS (fail-closed direction: a
  loopback browser cannot read the 401 body, but nothing leaks).
* WebSocket: the HTTP token gate does not run for WS scope, but
  TrustedHost does (evil Host -> 400 denial of the handshake) and the
  route-level check closes with 4401 when a configured token is missing
  or wrong. An Authorization header takes precedence over ?token=.
* Short tokens (<16 chars) are warn-only: lifespan logs the warning and
  the short token still works as the gate credential.

Run: $env:PYTHONPATH='src'; artifacts\\venv\\Scripts\\python.exe -m pytest \\
    tests/unit/test_gateway_security_matrix.py -q
"""

from __future__ import annotations

import json
import logging

import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketDenialResponse
from starlette.websockets import WebSocketDisconnect

from jarvis_one.gateway import state as gw_state
from jarvis_one.gateway.app import app

TOKEN = "test-token-1234567890abcdef"  # >= 16 chars
WRONG = "wrong-token-value"


@pytest.fixture(autouse=True)
def _clean_auth_state(monkeypatch):
    """No token / no extra hosts unless a test opts back in."""
    monkeypatch.delenv("JARVIS_GATEWAY_TOKEN", raising=False)
    monkeypatch.delenv("JARVIS__GATEWAY__AUTH_TOKEN", raising=False)
    monkeypatch.delenv("JARVIS__GATEWAY__ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("JARVIS_GATEWAY_ALLOWED_HOSTS", raising=False)
    monkeypatch.setitem(gw_state._state, "settings", {})
    yield


@pytest.fixture(scope="module")
def client():
    # Real lifespan: /api/health and /api/status need lifespan state.
    with TestClient(app) as test_client:
        yield test_client


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _set_token(monkeypatch, token: str = TOKEN) -> None:
    monkeypatch.setenv("JARVIS_GATEWAY_TOKEN", token)


# ── Host dimension ──────────────────────────────────────────────────────────

GOOD_HOSTS = [
    "127.0.0.1",
    "127.0.0.1:8000",
    "localhost",
    "localhost:3000",
    "testserver",
    "[::1]",
    "[::1]:8000",
    "LOCALHOST",  # Starlette lowercases the Host header before matching
]

BAD_HOSTS = [
    "evil.com",
    "127.0.0.1.evil.com",
    "localhost.evil.com",
    "sub.localhost",
    "localhost.",  # trailing dot: not the allowlisted literal -> 400
    "",
]


@pytest.mark.parametrize("host", GOOD_HOSTS)
def test_good_hosts_pass(client, host):
    assert client.get("/", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize("host", BAD_HOSTS)
@pytest.mark.parametrize("path", ["/", "/api/health", "/api/status", "/openapi.json"])
def test_bad_hosts_are_400_everywhere(client, host, path):
    resp = client.get(path, headers={"Host": host})
    assert resp.status_code == 400, (host, path)
    assert resp.text == "Invalid host header"


@pytest.mark.parametrize(
    ("host", "token", "expected"),
    [
        ("evil.com", None, 400),  # host check precedes the token gate
        ("evil.com", TOKEN, 400),  # a valid token never rescues a bad host
        ("127.0.0.1", None, 401),
        ("127.0.0.1", WRONG, 401),
        ("127.0.0.1", TOKEN, 200),
        ("testserver", TOKEN, 200),
    ],
)
def test_host_x_token_precedence(client, monkeypatch, host, token, expected):
    _set_token(monkeypatch)
    headers = {"Host": host}
    if token:
        headers.update(_auth(token))
    assert client.get("/api/status", headers=headers).status_code == expected


def test_bare_wildcard_allowed_hosts_env_does_not_disable_guard(client, monkeypatch):
    # A bare "*" in the allowlist is dropped by the sanitizer rather than
    # being handed to TrustedHostMiddleware as allow-any.
    monkeypatch.setenv("JARVIS__GATEWAY__ALLOWED_HOSTS", "*")
    assert client.get("/api/health", headers={"Host": "evil.com"}).status_code == 400
    assert (
        client.get("/api/health", headers={"Host": "anything.example.org"}).status_code
        == 400
    )


# ── Token dimension x paths ─────────────────────────────────────────────────

GATED_PATHS = ["/api/status", "/docs", "/redoc", "/docs/oauth2-redirect", "/openapi.json"]
OPEN_PATHS = ["/api/health", "/", "/ui/app.js"]


@pytest.mark.parametrize("path", GATED_PATHS)
def test_gated_surfaces_require_token(client, monkeypatch, path):
    _set_token(monkeypatch)
    resp = client.get(path)
    assert resp.status_code == 401, path
    assert resp.headers.get("www-authenticate") == "Bearer"
    assert resp.json() == {"detail": "unauthorized: valid bearer token required"}
    assert client.get(path, headers=_auth(WRONG)).status_code == 401
    assert client.get(path, headers=_auth(TOKEN)).status_code == 200


@pytest.mark.parametrize("path", OPEN_PATHS)
def test_open_surfaces_stay_open_with_token(client, monkeypatch, path):
    _set_token(monkeypatch)
    assert client.get(path).status_code == 200, path
    assert client.get(path, headers=_auth(WRONG)).status_code == 200, path
    assert client.get(path, headers=_auth(TOKEN)).status_code == 200, path


@pytest.mark.parametrize("path", GATED_PATHS + OPEN_PATHS)
def test_everything_public_when_no_token(client, path):
    assert client.get(path).status_code == 200, path


@pytest.mark.parametrize("path", ["/docs/", "/redoc/", "/openapi.json/", "/docs/oauth2-redirect/"])
def test_docs_trailing_slash_variants_are_gated(client, monkeypatch, path):
    # Regression: trailing-slash variants previously leaked a 307 redirect
    # to the canonical gated path for unauthenticated callers.
    _set_token(monkeypatch)
    assert client.get(path, follow_redirects=False).status_code == 401, path
    assert client.get(path, headers=_auth(TOKEN)).status_code == 200, path


def test_api_trailing_slash_stays_behind_prefix_gate(client, monkeypatch):
    _set_token(monkeypatch)
    assert client.get("/api/status/", follow_redirects=False).status_code == 401
    assert client.get("/api/status/", headers=_auth(TOKEN)).status_code == 200


@pytest.mark.parametrize(
    ("path", "expected_anon"),
    [
        ("/%61pi/status", 401),  # percent-encoded 'a': decoded before gating
        ("/api%2fstatus", 401),  # percent-encoded '/': decoded before gating
        ("/%64ocs", 401),  # percent-encoded docs path
        ("/docs%2f", 401),  # encoded trailing slash
        ("/API/status", 404),  # routing is case-sensitive: no handler
        ("/api", 404),  # bare /api has no route (prefix gate needs "/api/")
        ("//api/status", 404),
        ("/api//status", 401),  # prefix gate fires before routing (fail-closed)
    ],
)
def test_path_tricks_do_not_reach_gated_handlers(client, monkeypatch, path, expected_anon):
    _set_token(monkeypatch)
    resp = client.get(path, follow_redirects=False)
    assert resp.status_code == expected_anon, path
    if expected_anon == 401:
        assert resp.json() == {"detail": "unauthorized: valid bearer token required"}


def test_encoded_api_path_works_with_token(client, monkeypatch):
    _set_token(monkeypatch)
    assert client.get("/%61pi/status", headers=_auth(TOKEN)).status_code == 200


def test_token_from_settings(client, monkeypatch):
    monkeypatch.setitem(
        gw_state._state, "settings", {"gateway": {"auth_token": TOKEN}}
    )
    assert client.get("/api/status").status_code == 401
    assert client.get("/api/status", headers=_auth(TOKEN)).status_code == 200


# ── Authorization header parsing (token set, /api/status) ───────────────────

@pytest.mark.parametrize(
    ("label", "headers", "query", "expected"),
    [
        ("bearer lower-case scheme", _auth(TOKEN) | {"Authorization": f"bearer {TOKEN}"}, "", 200),
        ("tab separator", {"Authorization": f"Bearer\t{TOKEN}"}, "", 200),
        ("trailing space stripped", {"Authorization": f"Bearer {TOKEN} "}, "", 200),
        ("no space after scheme", {"Authorization": f"Bearer{TOKEN}"}, "", 401),
        ("basic scheme", {"Authorization": f"Basic {TOKEN}"}, "", 401),
        ("token plus extra word", {"Authorization": f"Bearer {TOKEN} extra"}, "", 401),
        ("query token alone not accepted on HTTP", {}, f"?token={TOKEN}", 401),
        (
            "duplicate headers, wrong first",
            [("Authorization", f"Bearer {WRONG}"), ("Authorization", f"Bearer {TOKEN}")],
            "",
            401,
        ),
        (
            "duplicate headers, right first",
            [("Authorization", f"Bearer {TOKEN}"), ("Authorization", f"Bearer {WRONG}")],
            "",
            200,
        ),
    ],
)
def test_authorization_parsing(client, monkeypatch, label, headers, query, expected):
    _set_token(monkeypatch)
    resp = client.get(f"/api/status{query}", headers=headers)
    assert resp.status_code == expected, label


# ── CORS dimension ──────────────────────────────────────────────────────────

LOOPBACK_ORIGIN = "http://127.0.0.1:8000"


def _preflight(client, path="/api/status", **headers):
    base = {"Access-Control-Request-Method": "GET"}
    base.update(headers)
    return client.options(path, headers=base)


@pytest.mark.parametrize(
    "origin",
    [
        LOOPBACK_ORIGIN,
        "http://localhost:3000",
    ],
)
def test_preflight_loopback_origin_ok_even_with_token(client, monkeypatch, origin):
    _set_token(monkeypatch)
    resp = _preflight(client, Origin=origin)
    assert resp.status_code == 200
    assert resp.headers.get("access-control-allow-origin") == origin


@pytest.mark.parametrize(
    "origin",
    [
        "http://evil.com",
        "http://127.0.0.1.evil.com",
        "http://localhost.evil.com",
        "http://127.0.0.1@evil.com",
        "https://127.0.0.1:8000",  # regex is http-only
        "null",
    ],
)
@pytest.mark.parametrize("token_set", [True, False])
def test_preflight_foreign_origin_rejected(client, monkeypatch, origin, token_set):
    if token_set:
        _set_token(monkeypatch)
    resp = _preflight(client, Origin=origin)
    assert resp.status_code == 400, origin
    assert resp.text == "Disallowed CORS origin"
    assert resp.headers.get("access-control-allow-origin") is None


@pytest.mark.parametrize("origin", [LOOPBACK_ORIGIN, "http://evil.com"])
def test_preflight_evil_host_never_reaches_cors(client, monkeypatch, origin):
    # TrustedHost is outermost: an evil Host preflight gets the host
    # rejection, not a CORS response (no allow-methods header either).
    _set_token(monkeypatch)
    resp = _preflight(client, Host="evil.com", Origin=origin)
    assert resp.status_code == 400
    assert resp.text == "Invalid host header"
    assert resp.headers.get("access-control-allow-origin") is None
    assert "access-control-allow-methods" not in resp.headers


def test_simple_request_cors_headers_follow_origin(client, monkeypatch):
    _set_token(monkeypatch)
    ok = client.get(
        "/api/status", headers={"Origin": LOOPBACK_ORIGIN, **_auth(TOKEN)}
    )
    assert ok.status_code == 200
    assert ok.headers.get("access-control-allow-origin") == LOOPBACK_ORIGIN
    # A non-browser caller can send any Origin; CORS only governs whether
    # a browser may read the response.
    foreign = client.get("/api/status", headers={"Origin": "http://evil.com", **_auth(TOKEN)})
    assert foreign.status_code == 200
    assert foreign.headers.get("access-control-allow-origin") is None


def test_token_gate_401_carries_no_cors_header(client, monkeypatch):
    # Interaction pin: the token gate wraps CORSMiddleware, so its 401
    # never gets an ACAO header — even for a loopback Origin. Fail-closed
    # (the console cannot read the 401 body), pinned so a future
    # middleware reorder is a conscious change.
    _set_token(monkeypatch)
    resp = client.get("/api/status", headers={"Origin": LOOPBACK_ORIGIN})
    assert resp.status_code == 401
    assert resp.headers.get("access-control-allow-origin") is None


def test_non_preflight_options_reaches_router_not_handler(client, monkeypatch):
    _set_token(monkeypatch)
    resp = client.options("/api/status")  # no Origin / request-method headers
    assert resp.status_code == 405
    assert resp.headers.get("allow") in {"GET", "GET, HEAD"}
    assert resp.json() == {"detail": "Method Not Allowed"}


def test_foreign_simple_post_blocked_by_token_gate(client, monkeypatch):
    # Browser-faithful "simple request": text/plain body, no preflight.
    # With a token configured the gate 401s before the handler, so a
    # cross-site form/fetch cannot trigger state-changing routes.
    payload = json.dumps({"session_id": "matrix", "query": "hello"})
    headers = {"Origin": "http://evil.com", "Content-Type": "text/plain"}
    _set_token(monkeypatch)
    resp = client.post("/api/memory/recall", content=payload, headers=headers)
    assert resp.status_code == 401
    assert resp.headers.get("www-authenticate") == "Bearer"


def test_foreign_simple_post_does_not_execute_without_token(client):
    # The browser can *send* a simple request, but it cannot set
    # Content-Type: application/json without a preflight (which a
    # foreign Origin fails above). FastAPI therefore rejects the
    # text/plain body with 422 before the handler executes — so even
    # in no-token mode a cross-site POST gains no execution. (Simple
    # GETs do reach read handlers; responses stay unreadable: no ACAO.)
    payload = json.dumps({"session_id": "matrix", "query": "hello"})
    headers = {"Origin": "http://evil.com", "Content-Type": "text/plain"}
    resp = client.post("/api/memory/recall", content=payload, headers=headers)
    assert resp.status_code == 422
    assert resp.headers.get("access-control-allow-origin") is None


# ── WebSocket dimension ─────────────────────────────────────────────────────

def _ws_outcome(client, path, headers=None):
    try:
        with client.websocket_connect(path, headers=headers or {}) as ws:
            ws.send_text('{"type": "ping", "message": "hello"}')
            return ("connected", ws.receive_json())
    except WebSocketDenialResponse as exc:  # subclass of WebSocketDisconnect: first
        return ("denial", exc.status_code, exc.content)
    except WebSocketDisconnect as exc:
        return ("disconnect", exc.code)


def test_ws_evil_host_handshake_denied_without_token(client):
    # TrustedHost covers WS scope: the handshake is denied with 400
    # before the route handler (which has no host check of its own).
    outcome = _ws_outcome(client, "/api/ws/matrix", headers={"Host": "evil.com"})
    assert outcome[0] == "denial"
    assert outcome[1] == 400
    assert outcome[2] == b"Invalid host header"


def test_ws_foreign_origin_connects_without_token(client):
    # Pin: CORS does not apply to WS and there is no Origin check; the
    # no-token loopback default accepts the connection (see HTTP note).
    outcome = _ws_outcome(
        client,
        "/api/ws/matrix",
        headers={"Origin": "http://evil.com", "Host": "127.0.0.1"},
    )
    assert outcome == ("connected", {"type": "pong"})


@pytest.mark.parametrize(
    ("label", "path_suffix", "headers"),
    [
        ("no credentials", "", {}),
        ("wrong header token", "", _auth(WRONG)),
        ("wrong header + right query", f"?token={TOKEN}", _auth(WRONG)),
    ],
)
def test_ws_rejected_when_token_required(client, monkeypatch, label, path_suffix, headers):
    _set_token(monkeypatch)
    outcome = _ws_outcome(client, f"/api/ws/matrix{path_suffix}", headers=headers)
    assert outcome == ("disconnect", 4401), label


@pytest.mark.parametrize(
    ("label", "path_suffix", "headers"),
    [
        ("right header", "", _auth(TOKEN)),
        ("right query", f"?token={TOKEN}", {}),
        ("right header + wrong query", "?token=wrong", _auth(TOKEN)),
    ],
)
def test_ws_accepted_with_token(client, monkeypatch, label, path_suffix, headers):
    _set_token(monkeypatch)
    outcome = _ws_outcome(client, f"/api/ws/matrix{path_suffix}", headers=headers)
    assert outcome == ("connected", {"type": "pong"}), label


@pytest.mark.parametrize(
    "headers",
    [
        {"Host": "evil.com"},  # denial precedes the 4401 token close
        {"Host": "evil.com", **_auth(TOKEN)},
        {"Host": "evil.com", "Origin": "http://evil.com"},
    ],
)
def test_ws_evil_host_denied_even_with_token(client, monkeypatch, headers):
    _set_token(monkeypatch)
    path = f"/api/ws/matrix?token={TOKEN}"
    outcome = _ws_outcome(client, path, headers=headers)
    assert outcome[0] == "denial", headers
    assert outcome[1] == 400
    assert outcome[2] == b"Invalid host header"


def test_ws_route_over_plain_http_is_gated(client, monkeypatch):
    # A plain HTTP GET on the WS path never upgrades; the HTTP token
    # gate still applies to it (/api/ prefix).
    _set_token(monkeypatch)
    assert client.get("/api/ws/matrix").status_code == 401
    assert client.get("/api/ws/matrix", headers=_auth(WRONG)).status_code == 401
    assert client.get("/api/ws/matrix", headers=_auth(TOKEN)).status_code == 404


# ── Short-token warn-only behavior through real lifespan ────────────────────

def test_short_token_warns_at_startup_but_still_gates(monkeypatch, caplog):
    # <16 chars: validate_bind_auth logs a warning (pinned boundary cases
    # live in test_gateway_trustedhost.py) but startup proceeds and the
    # short token is the working gate credential.
    monkeypatch.setenv("JARVIS_GATEWAY_TOKEN", "short123")  # 8 chars
    with caplog.at_level(logging.WARNING, logger="jarvis_one.gateway"):
        with TestClient(app) as short_client:
            assert short_client.get("/api/status").status_code == 401
            assert (
                short_client.get("/api/status", headers=_auth("short123")).status_code
                == 200
            )
            assert short_client.get("/api/health").status_code == 200
    assert "short (<16 chars)" in caplog.text
    assert any(
        r.name == "jarvis_one.gateway" and r.levelno == logging.WARNING
        for r in caplog.records
    )


def test_ws_browser_protocol_authentication(client, monkeypatch):
    _set_token(monkeypatch)
    path = "/api/ws/__events__"
    protocols = ["jarvis.events", "jarvis.token." + TOKEN.encode().hex()]
    with client.websocket_connect(path, subprotocols=protocols) as ws:
        assert ws.accepted_subprotocol == "jarvis.events"
        ws.send_json({"type": "ping"})
        assert ws.receive_json()["type"] == "pong"
    for bad in ("invalid", "00", "ff"):
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(path, subprotocols=["jarvis.events", "jarvis.token." + bad]):
                pytest.fail("invalid browser credential accepted")

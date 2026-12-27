# Challange 47 — Live Local HTTP JSON API (Build -> Start -> Curl -> Stop -> Verify)

Tests real end-to-end backend service engineering:
1. Build a stdlib `http.server` JSON API (`api_server.py`) with `/health` and `/sum?a=7&b=5`.
2. Start it on a free loopback port, verify live HTTP `200` JSON responses (`{"ok": true}` and `{"sum": 12}`).
3. Cleanly shut down the server process and confirm the port is closed afterward.


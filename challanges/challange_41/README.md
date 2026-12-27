# Challange 41 — Heartbeat Tick & Background Goal Queue Worker

Exercises live gateway autonomous loop endpoints:
1. `GET /api/heartbeat/status` + `POST /api/heartbeat/tick`
2. `POST /api/goals/enqueue` (read-only telemetry goal) -> poll `GET /api/goals/{id}` until finished or recorded.


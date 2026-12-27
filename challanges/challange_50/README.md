# Challange 50 — ULTIMATE BOSS: Autonomous Full-Stack JARVIS Verification

Integrates every major non-voice capability end-to-end:
1. Live Web Research (`research.deep_run`) on HTTP rate limiting (`token bucket`).
2. `MemoryAPI` isolated session isolation + cross-session recall check.
3. `vision_vlm` OCR on a generated spec card (`RATE_CAP=5`, `REFILL=2`, `UNIT=req_s`).
4. `UndoJournal` edit + exact SHA-256 restore on `policy.json`.
5. Two-phase coding (`rate_gate.py` + `test_rate_gate.py` + `pytest` + hidden holdout).
6. `CodeGraph` indexing + `boss50_bundle.zip` verification.
7. Gateway health check (`llama_swap_8080`, `gateway_8000`, `0` hung workers).


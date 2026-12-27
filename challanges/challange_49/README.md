# Challange 49 — Tier-0 Latency, Concurrency & Disconnect Cancellation Resilience

Verifies:
1. Warm Tier-0 clock (`/api/chat` `"what time is it right now"`) responds `< 250ms` with `0` LLM calls.
2. Concurrent burst of 3 Tier-0 requests all return `200 OK` cleanly.
3. Aborting an in-flight slow request mid-stream does NOT wedge `:8000` (subsequent Tier-0 call succeeds `< 300ms`).


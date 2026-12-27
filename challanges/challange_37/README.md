# Challange 37 — Memory Session Isolation vs Explicit Cross-Session Recall

Strictly verifies the `AGENTS.md` contract:
- `MemoryAPI.recall(session_b, query)` (`cross_session=False` default) MUST NOT leak `session_a` secret token.
- `MemoryAPI.recall(session_b, query, cross_session=True)` MUST recall it cleanly!


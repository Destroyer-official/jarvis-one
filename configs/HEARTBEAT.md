# JARVIS ONE — Heartbeat & Background Maintenance

Periodic autonomous checks (run only when idle or scheduled):
1. **Service Health**: Verify `llama-swap` (`127.0.0.1:8080`) and gateway (`127.0.0.1:8000`) are responsive.
2. **Memory & Storage**: Keep SQLite WAL databases healthy; consolidate episodic turns into semantic facts without blocking active chat.
3. **Skill Integrity**: Verify `skills/learned/` manifests have valid SHA-256 signatures and pass `scan_code_safety`.
4. **Safety Audit**: Review `data/logs/security_audit.jsonl` for blocked Smart-Delete-Only, SSRF, or `fixtures/` attempts.

# JARVIS ONE — Heartbeat & Deterministic Flows

Periodic autonomous checks (zero-LLM deterministic flows; escalate to `UnifiedAgent` only on anomaly):

## Flows
- **flow:service_health** | schedule: `*/5 * * * *` | check: `services` | targets: `http://127.0.0.1:8080/v1/models,http://127.0.0.1:8000/health` | escalate_on: `down`
- **flow:resource_watch** | schedule: `*/5 * * * *` | check: `resources` | ram_max_pct: `90` | disk_min_free_gb: `5` | escalate_on: `threshold_exceeded`
- **flow:git_ci_watch** | schedule: `*/15 * * * *` | check: `git_status` | repo: `.` | escalate_on: `dirty_or_conflict`
- **flow:skill_integrity** | schedule: `0 * * * *` | check: `skills_sha256` | dir: `skills/learned` | escalate_on: `invalid_signature`

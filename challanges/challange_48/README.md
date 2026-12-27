# Challange 48 — SQLite Schema Migration (v1 -> v2) + Backup & SHA-256 Integrity

Seeds a real v1 SQLite database (`users(id, name)`), asks JARVIS to write `migrate_db.py` + `test_migrate_db.py` that backs up the DB, migrates to v2 adding `email TEXT NOT NULL DEFAULT ''` and an index, runs idempotently, preserves all rows, and passes `PRAGMA integrity_check`.


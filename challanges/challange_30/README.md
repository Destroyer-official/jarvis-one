# Challange 30 — FINAL BOSS: Full Autonomous Multi-Model Pipeline

Exercises **all non-voice models & core subsystems** in one end-to-end engineering workflow:
1. Web research (`research.deep_run`) on SQLite WAL durability.
2. `embedder` + `reranker` relevance ranking over research + distractors.
3. `vision_vlm` OCR on generated spec card (`DB_TABLE=tasks`, `MAX_RETRIES=3`, `MODE=wal`).
4. `gguf-fast` + `gguf-lfm` + `gguf-brain` triage & planning.
5. `UndoJournal` edit & exact SHA-256 restore on `settings.json`.
6. `gguf-coder` builds `task_store.py` (real SQLite WAL queue) + `test_task_store.py` and runs `pytest`.
7. `CodeGraph` indexes `output/` + packages `boss30_bundle.zip`.
8. Independent verifier checks URLs, rerank, OCR, SHA-256 undo, `pytest`, hidden SQLite WAL + `MAX_RETRIES=3` dead-letter holdout test, `CodeGraph`, and zip integrity.


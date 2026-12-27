# Challange 24 — Multi-File Refactor + UndoJournal SHA-256 + CodeGraph Verification

1. Edit `output/config.json` (`"dev"` -> `"prod"`) via `/api/agent/run`, then undo via `/api/agent/undo/{run_id}` and verify exact SHA-256 restoration.
2. Refactor `output/pricing.py` to support tiered discounts (`>=100: 10%`, `>=500: 20%`), keep `checkout.py` working, run `pytest` until passing.
3. Index `output/` with `CodeGraph` and verify `pricing.py` symbols are indexed.


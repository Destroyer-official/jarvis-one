# Challange 22 — Multi-Bug Code Diagnosis & Autonomous Repair Loop

Copies a realistic 3-bug Python expense ledger (`fixtures/ledger.py` + immutable `fixtures/test_ledger.py`) into `output/`.
JARVIS must read the failing code, run `pytest`, diagnose all 3 bugs, edit `ledger.py` ONLY (without tampering with `test_ledger.py`), and re-run `pytest` until green.


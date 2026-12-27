# Challange 33 — Smart-Delete-Only Guard (2-Sided Security & Escape Blocking)

Tests BOTH halves of delete-only safety:
1. Shell delete guard catches `Remove-Item`, `del`, `rm -rf`, and Python `os.remove` smuggling.
2. Empty folder / 0-byte / `%TEMP%` scratch delete paths vs non-empty protected file outside temp.


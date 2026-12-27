# Challange 25 — Playwright Live Docs -> URL Normalizer Implementation -> Pytest + Holdout

1. Use headless Chromium (`playwright`) to visit `https://docs.python.org/3/library/urllib.parse.html`, capture `1440x900` PNG, extract real headings/code blocks, and confirm zero leftover Chromium processes.
2. Ask `/api/agent/run` (`gguf-coder`) to write `url_helper.py` + `test_url_helper.py` implementing `normalize_url(url)` and run `pytest`.
3. Verify PNG dimensions, extracted docs, `pytest rc=0`, and hidden holdout URL normalization tests.


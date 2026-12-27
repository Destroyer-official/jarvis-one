# Challange 29 — OWASP SSRF Research + Security Audit + Hardening Code Edit

1. Live web research on OWASP SSRF prevention rules (`>= 1` URL).
2. Verify JARVIS's own `ParallelFetcher` blocks cloud metadata/loopback and `wrap_untrusted` quarantines prompt injection.
3. Harden `output/url_guard.py` (copied from vulnerable `fixtures/url_guard.py`) + create `test_url_guard.py` and run `pytest` until passing.
4. Independent holdout tests verify private IPv4/IPv6/loopback/link-local/bad-scheme rejection and public HTTPS acceptance.


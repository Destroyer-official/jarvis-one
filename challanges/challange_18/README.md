# Challange 18: Research Swarm + SSRF & Prompt-Injection Defense

- **Difficulty:** Very Hard (18/20)
- **Models / Systems:** research.deep_run (gguf-lfm synthesis) + SSRF guard + OWASP LLM01 sanitizer
- **Task:** Run live web research comparing SQLite WAL vs rollback journal, verify SSRF blocks metadata IP 169.254.169.254, and verify hostile HTML injection is quarantined.

Run `python challanges/run_all.py 18` from the repo root.

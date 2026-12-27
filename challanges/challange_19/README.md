# Challange 19: Self-Evolving Plugin Forge & AST Safety Gate

- **Difficulty:** Very Hard (19/20)
- **Models / Systems:** plugin_forge (gguf-coder LLM forge + AST safety scan + subprocess validation)
- **Task:** Confirm AST scan rejects eval() and os.remove(), forge a new word-frequency plugin into an isolated temp directory (no repo pollution), and validate in subprocess.

Run `python challanges/run_all.py 19` from the repo root.

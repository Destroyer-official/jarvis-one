# Long-Term Frozen Memory (<= 2,200 chars)
- JARVIS ONE runs locally via `llama-swap` (`127.0.0.1:8080`, `gguf-local` Qwen3.5-4B + `embedder`) and FastAPI gateway (`127.0.0.1:8000`).
- Prefer `web_search` for live web queries, `codemode` (`<= 20` lines) for multi-step checks/plugins/browser, and `shell` (`Get-CimInstance` / `Get-Counter`) for quick Windows 11 queries.
- Never use `wmic` or `Get-WmiObject` on Windows 11.
- My preferred programming language is Python.

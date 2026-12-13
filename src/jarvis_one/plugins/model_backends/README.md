# model_backends

**Purpose:** selectable chat/model backends, including the legacy apps
(DialoGPT, Mistral variants, Phi-1.5, FastChat, enhanced assistant).
**Status:** implemented in Phase 8; reuses the kernel router attached in the
post-1.0 follow-up. Legacy scripts stay at `legacy/apps/` and are never
imported; each model is configured as an offline backend.
**Dependencies:** `httpx` (Ollama); optional `transformers` + `torch` for
legacy Hugging Face models.
**Interface:** `models.backends`, `models.generate`, `models.status`.

Backends are lazy. Legacy models load from a local directory only
(`local_files_only=True`); a missing directory is reported as unavailable and
nothing is downloaded. Ollama is probed with a short timeout and reported
honestly when offline. When the gateway attaches the kernel router, these tools
reuse its registry and failover order instead of building a second one.

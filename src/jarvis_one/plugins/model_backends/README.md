# model_backends

**Purpose:** additional chat/model backends from the legacy apps (DialoGPT,
Mistral variants, Phi-1.5, FastChat, enhanced assistant).
**Status:** legacy scripts at `legacy/apps/`; adapters are Phase 8.
**Interface:** register each backend with the provider registry as a
`ChatBackend`; lazy-load so a missing model never blocks the kernel.

Local GGUF and Ollama remain the default providers.

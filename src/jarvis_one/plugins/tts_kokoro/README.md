# tts_kokoro

**Purpose:** fast local text-to-speech for the voice loop.
**Status:** existing code lives in `jarvis_one/ui/voice_agent.py`; the adapter is
extracted here in Phase 4.
**Source:** `personal_assistance/src/ui/voice_agent.py` (upstream project).
**Interface:** implements a `TTSProvider` with `speak(text)` and
`speak_stream(chunks)`.
**Dependencies:** `kokoro-onnx`, `sounddevice` (see `requirements/voice.txt`).

No kernel code should import this package directly; access it through the
plugin registry and the `voice.*` events.

# stt_whisper

**Purpose:** speech-to-text, wake word, and voice activity detection.
**Status:** existing code in `jarvis_one/ui/hearing_agent.py` and
`wake_word_engine.py`; adapter is Phase 4.
**Dependencies:** `faster-whisper`, `openwakeword`, `sounddevice`, Silero VAD
(`requirements/voice.txt`).
**Interface:** `STTProvider.transcribe(audio)` plus `voice.transcript` events.

Privacy: microphone capture is off unless explicitly started by the user.

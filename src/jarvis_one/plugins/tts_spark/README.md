# tts_spark

**Purpose:** high-quality zero-shot voice cloning.
**Status:** upstream engine vendored at `vendor/Spark-TTS`; adapter is Phase 4.
**Runtime:** isolated Python 3.12 + CUDA service (never imported into the core
process). Suggested port: `8101`.
**Dependencies:** `requirements/spark.txt`.
**Interface:** HTTP service + `TTSProvider` adapter; graceful fallback to
`tts_kokoro` when the GPU or service is unavailable.

This package will contain the client adapter and service contract only. The
PyTorch model code stays in `vendor/Spark-TTS`.

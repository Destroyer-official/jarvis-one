# Phase 5 Report — Vision (YOLO)

- **Date:** 2026-12-13
- **Status:** Complete
- **Plugin:** `src/jarvis_one/plugins/vision_yolo/`
- **Contracts:** `platform/vision.py`, `platform/vision_providers.py`
- **Tests:** `tests/unit/test_vision_plugin.py` (18 tests)

---

## 1. What was built

| Piece | Purpose |
|---|---|
| `platform/vision.py` | `Frame`, `BoundingBox`, `DetectionResult`, `VisionConfig`, COCO labels |
| `platform/vision_providers.py` | `VisionProvider` ABC (`detect`, `detect_many`, `model_status`) |
| `plugins/vision_yolo/plugin.py` | Ultralytics YOLOv8 backend with lazy loading and graceful degradation |
| `gateway/routes.py` | `/api/vision/{detect,describe,capture,status,classes}` |
| `configs/jarvis.yaml` | `vision.*` settings (`model`, `device`, thresholds, `auto_download`) |

### Tools exposed to agents

| Tool | Safety | Description |
|---|---|---|
| `vision.detect` | safe | Bounding boxes + counts for a base64 image |
| `vision.describe` | safe | Plain-language summary ("I can see 4 people and 1 bus") |
| `vision.capture` | caution | Capture one camera frame, then detect |
| `vision.status` | safe | Backend/model/device snapshot |
| `vision.classes` | safe | Classes the loaded detector recognises |

Every successful detection publishes a `vision.detection` event on the bus
(`source=image|camera`, `count`, `counts`, `model`), so other plugins can react
without importing this one.

## 2. Design decisions

- **Offline-first.** Weights are resolved from `models/vision/`; the plugin
  never downloads unless `vision.auto_download: true`. Missing weights return
  `available: false` with an actionable error — the kernel never crashes.
- **Lazy model loading.** `setup()` only reads config. The model is loaded on
  the first inference, in a worker thread, so gateway startup stays fast.
- **Honest status.** `vision.status` reports `loaded`, `model_path`, `device`,
  `backend`, `classes` and `error`, matching the Phase 1 "no fake success"
  rule.
- **Base classes first.** Any future backend (ONNX Runtime, a VLM, a cloud
  detector) can implement `VisionProvider` and be discovered automatically.

## 3. Verification

| Check | Result |
|---|---|
| Full unit suite | **36 passed** |
| Gateway e2e (`scripts/dev/test_gateway_e2e.py`) | **12/12 passed** |
| Real YOLOv8n inference (Ultralytics `bus.jpg`) | 4 people + 1 bus, 87% bus confidence |
| `vision.describe` | "I can see 4 people and 1 bus." |
| Event bus | `vision.detection` published per call |
| No-weights / no-camera paths | Graceful `available: false`, no exceptions |

Model weights (`models/vision/yolov8n.pt`, 6.2 MB) are git-ignored.

## 4. Notes

- `ultralytics` and `opencv-python` were added to the runtime venv from
  `requirements/vision.txt`.
- OpenWakeWord and Silero VAD remain opt-in downloads; the wake-word plugin now
  reports `status: unavailable` instead of raising, and accepts
  `wake_words`/`sensitivity` overrides.
- The gateway now sets plugins up lazily via `PluginRegistry.ensure_setup()`,
  which removed the previous 503-on-first-request problem without blocking
  startup.

## 5. Next: Phase 6 — Research + AVIS

1. Wrap `AGI/AVIS` as `plugins/research_avis` (`verify_claim`, `drift_check`,
   `halt_decision`).
2. Index `AGI/Research_Papers` PDFs into the semantic store.
3. Deep-research pipeline: plan → retrieve → read → synthesize → cite.
4. Citation viewer in the web UI.

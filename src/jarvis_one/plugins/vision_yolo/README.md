# vision_yolo

**Purpose:** webcam and image object detection.
**Status:** legacy scripts at `legacy/apps/webcam_object_detection/`; adapter is
Phase 5.
**Dependencies:** `ultralytics`, `opencv-python` (`requirements/vision.txt`).
**Interface:** emits `vision.detection` events and exposes `vision.describe`.
**Behavior:** explicit camera start/stop, FPS guard, graceful no-camera mode.

The legacy scripts are reference implementations only; do not import them from
the kernel.

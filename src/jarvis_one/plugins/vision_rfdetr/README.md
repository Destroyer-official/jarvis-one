# vision_rfdetr

**Purpose:** RF-DETR object detection (official COCO Nano weights, 384x384
input) running directly on ONNX Runtime — no `rfdetr`/`torch` import at
inference time. Exposed via the `rfdetr.status` and `rfdetr.detect` tools.
**Status:** plugin code complete; loads `models/vision/rf-detr-nano.onnx`
(lazily, on first use) and degrades gracefully when it is absent.
**Dependencies:** `onnxruntime` (core, `requirements/core.txt`), `numpy`,
`Pillow` (or `opencv-python` for image decoding). Exporting the ONNX
artifact additionally needs `rfdetr` + `onnx` (build-time only).

## Weights (no account / licence hack)

The official RF-DETR Nano checkpoint is publicly downloadable without any
account or token from Roboflow's release CDN (the same URL hard-coded in
`rfdetr.assets.model_weights.ModelWeights.RF_DETR_NANO`):

- URL: `https://repo.roboflow.com/rfdetr/nano_coco/checkpoint_best_regular.pth`
  (HTTP 200 unauthenticated; the HuggingFace mirrors
  `Roboflow/rf-detr-nano` / `rf-detr-small` are likewise `gated=False`,
  apache-2.0, but ship safetensors rather than the checkpoint used here)
- Size: 366,287,238 bytes; MD5 `fb6504cce7fbdc783f7a46991f07639f`
  (validated after download; see `ModelWeights.RF_DETR_NANO`)

Export to ONNX (FP32 for CPU ONNX Runtime):

```python
from rfdetr import RFDETRNano

model = RFDETRNano(pretrain_weights="models/vision/rf-detr-nano.pth")
model.export(
    output_dir="models/vision",
    format="onnx",
    fp16=False,
    output_name="rf-detr-nano.onnx",
)
```

## ONNX contract

- Input: single NCHW float32 tensor `input` (`1x3x384x384` for Nano),
  ImageNet-normalised (`mean=[0.485,0.456,0.406]`, `std=[0.229,0.224,0.225]`)
  after a half-pixel bilinear resize with no antialiasing — mirroring
  upstream `RFDETR.predict` preprocessing.
- Outputs (matched **by tensor name**): `dets` = `(1, 300, 4)` normalised
  `cxcywh` boxes; `labels` = `(1, 300, C)` raw class logits.
- Decoding: per-class sigmoid, rank all query/class pairs, keep the top
  `num_select` (300) scoring above the confidence threshold (default 0.3),
  convert `cxcywh` -> pixel `xyxy`. No NMS (DETR set prediction); an `iou`
  argument is accepted for `VisionProvider` compatibility and ignored.
- Classes: the COCO checkpoint uses sparse category ids (dog = 18, not the
  contiguous 16 used by YOLO). Slots are mapped through the sparse COCO
  table and reported with the platform's contiguous 0-based COCO
  `class_id`, so `vision_yolo` and `vision_rfdetr` results are comparable.

## Config (`vision_rfdetr` settings section)

`model_path` / `onnx_path` / `path` / `model` (.onnx path or filename,
default `models/vision/rf-detr-nano.onnx`), `device` (`cpu`|`cuda`|`auto`),
`confidence_threshold`, `num_select`, `input_size`, `enabled`.

## Tools

- `rfdetr.detect(image_b64, confidence?)` -> detection result dict
  (`available`, `model`, `image_width/height`, `inference_ms`, `count`,
  `counts`, `detections[]` with `x1/y1/x2/y2/class_id/class_name/confidence`).
- `rfdetr.status()` -> backend/weights/device/session status dict.

Emits `rfdetr.detection` events on the bus (source plugin `vision_rfdetr`).

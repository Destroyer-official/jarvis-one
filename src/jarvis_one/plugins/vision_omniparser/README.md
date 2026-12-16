# OmniParser v2 GUI grounding plugin

Grounds interactive elements in a screenshot using Microsoft's OmniParser v2:
the icon detector finds element boxes, the optional Florence-2 captioner
describes each crop, and an optional `query` ranks elements by transparent
caption-token overlap.

Tools:

- `omniparser.ground(image_b64, query?, confidence?, iou?, use_captioner?)`
- `omniparser.status`

## Weights (official, ungated — no account needed)

Source: `microsoft/OmniParser-v2.0` on Hugging Face (`gated: false`).
Detector weights live in `models/vision/omniparser/` (gitignored,
local-first; the plugin itself never downloads):

| file | bytes | SHA-256 | origin |
| --- | ---: | --- | --- |
| `icon_detect/model.pt` | 40,623,819 | `dab3d4351ad00b035db829909a4db98354d5a90f6990e4ac00222a9a95d4bf57` | OmniParser-v2.0 `icon_detect/model.pt` (verified vs HF LFS oid; kept) |
| `icon_detect/{model.yaml,train_args.yaml}` | small | — | OmniParser-v2.0 `icon_detect/` (kept) |

Detection runs with Ultralytics `YOLO(model.pt)` (single class `icon`),
native-size `imgsz=(h, w)` as upstream — no custom YOLOv9 code needed for
this checkpoint. Not downloaded: `icon_detect_v3/model.pt` (281 MB YOLOv9-E
checkpoint; needs upstream's custom `YOLOv9Detector` code rather than
Ultralytics).

## Captioner: researched, downloaded, verified — then removed (incompatible)

`icon_caption/model.safetensors` (Florence-2-base-ft, 1,083,916,964 bytes,
sha256 `01b934b0fe2d07b181e2d07752f16ae27c9d0ea88ddffe13a9a003aa9680f233`,
verified against the HF LFS oid) plus processor/tokenizer files from
`microsoft/Florence-2-base` were downloaded and hash-verified. Inference
then proved impossible in this environment (transformers 5.27.1) by three
independent routes — see "Captioner compatibility" below — so the 1.08 GB
download (and the locally fetched upstream remote-code files) were deleted
rather than kept as dead weight. Re-download instructions are in the
plugin's error messages / `omniparser.status`.

### Captioner compatibility (exact blockers, transformers 5.27.1)

The checkpoint is a remote-code checkpoint (`auto_map` to
`microsoft/Florence-2-base-ft` code, `text_config.model_type =
"florence2_language"`, keys `language_model.model.*` /
`vision_tower.*` / `image_projection`):

1. Native processor: `AutoProcessor.from_pretrained(...,
   trust_remote_code=False)` fails with
   `TokenizersBackend has no attribute image_token` (v5 loads a
   `TokenizersBackend` tokenizer lacking the Florence `image_token` /
   special-token attributes). Manually constructing
   `Florence2Processor` with a patched `BartTokenizerFast` works up to the
   model load.
2. Native model: config loading fails with
   `ValueError: Unrecognized model type for subconfig: florence2_language`;
   and even patched, checkpoint keys don't match native
   `Florence2ForConditionalGeneration` (`model.language_model.*`,
   `lm_head.weight` tied) — loading would silently random-init mismatched
   tensors. The plugin explicitly refuses this path.
3. Upstream remote code (`microsoft/Florence-2-base-ft`
   `configuration_florence2.py` / `modeling_florence2.py`, fetched locally,
   `trust_remote_code=True`): crashes on transformers 5.x with
   `AttributeError: 'Florence2LanguageConfig' object has no attribute
   'forced_bos_token_id'`.

Also note the first two Python download attempts died under RAM pressure
(hf-xet Rust: `memory allocation of 66998888 bytes failed`; httpx2:
`MemoryError`); the file was finally fetched intact with resumable `curl`.

Until a compatible transformers/remote-code combination is available,
grounding is boxes-only: captions are `""` with
`caption_source: "unavailable"` and an explicit `captioner.note`, and no
query match is claimed (`best_match: null`) without a caption signal. The
caption code path (native loading, guarded against remote-code
checkpoints) and the injected-seam tests remain in place.

## Honest degradation

- Detector weights missing → `available: false`, expected path + source repo
  in the error, no boxes.
- Captioner missing/incompatible/failing → boxes are still returned by the
  real detector, with `caption: ""`, `caption_source: "unavailable"` and an
  explicit `captioner.note`. With a query but no captions, ranking falls
  back to detector confidence and `best_match` stays `null` — nothing is
  claimed as matched without a caption signal.
- Query scoring is lexical token overlap (`query_score`), not a semantic
  matcher. Feed the returned captions to an LLM/VLM for semantic grounding
  if needed.
- Upstream's OCR stage (EasyOCR/PaddleOCR merging text boxes) is not wired:
  those packages are not installed in this environment.

## Licensing note

The detector checkpoint ships with the AGPL-3.0 LICENSE text in
`icon_detect/` (Ultralytics-origin weights; upstream README notes earlier
Ultralytics-based detectors retain AGPL). The caption model is MIT-licensed
per upstream. Review before redistributing the weights.

## Config

```json
"vision_omniparser": {
  "model_path": "models/vision/omniparser/icon_detect/model.pt",
  "caption_path": "models/vision/omniparser/icon_caption",
  "device": "cpu",
  "enabled": true
}
```

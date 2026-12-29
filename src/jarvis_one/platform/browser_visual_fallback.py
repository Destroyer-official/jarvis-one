"""Plug-and-Play Config-Driven Escalating Visual Fallback (JARVIS v3.2).

Strict DOM+A11y-first discipline (0 vision cost by default):
* Escalates ONLY when a snapshot reports ``< 3`` interactive DOM nodes (e.g.,
  ``<canvas>``, WebGL, image-only widgets) OR after ``2`` failed DOM attempts
  on the same target.
* Tier 2 (0 LLM swap): local Set-of-Marks ONNX (``omniparser_onnx`` /
  ``vision_rfdetr`` / ``disabled``) with Python 3.15-safe provider selection
  (``DmlExecutionProvider`` on Python <= 3.14 or optional ``tier2_python_exe``,
  falling back cleanly to ``CPUExecutionProvider`` or graceful skip).
* Tier 3 (exclusive ``llama-swap`` slot): swappable 1B-4B Vulkan GGUF VLM
  configured via ``browser.visual_fallback.tier3_vlm_model`` in
  ``configs/jarvis.yaml`` (``1280x720``, ``max_tokens=512``).
"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

import yaml

from jarvis_one.platform.paths import CONFIG_DIR, MODELS_DIR

logger = logging.getLogger(__name__)

DEFAULT_VISUAL_FALLBACK_CONFIG: dict[str, Any] = {
    "enabled": True,
    "min_dom_nodes": 3,
    "max_dom_failures": 2,
    "screenshot_width": 1280,
    "screenshot_height": 720,
    "max_tokens": 512,
    "tier2_detector": "omniparser_onnx",  # omniparser_onnx | vision_rfdetr | disabled
    "tier2_python_exe": "",
    "tier3_vlm_model": "vision_vlm",
    "llama_swap_base_url": "http://127.0.0.1:8080/v1",
}

_XY_JSON_RE = re.compile(r"\{[^{}]*\"x\"\s*:\s*([0-9]+(?:\.[0-9]+)?)[^{}]*\"y\"\s*:\s*([0-9]+(?:\.[0-9]+)?)[^{}]*\}")
_XY_PAIR_RE = re.compile(r"\(?\s*([0-9]{1,4}(?:\.[0-9]+)?)\s*,\s*([0-9]{1,4}(?:\.[0-9]+)?)\s*\)?")


def load_visual_fallback_config(config_path: Optional[Path] = None) -> dict[str, Any]:
    """Load ``browser.visual_fallback`` from ``configs/jarvis.yaml`` with safe defaults."""
    cfg = dict(DEFAULT_VISUAL_FALLBACK_CONFIG)
    path = Path(config_path or (CONFIG_DIR / "jarvis.yaml"))
    if path.is_file():
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            if isinstance(data, dict):
                browser_sec = data.get("browser") or {}
                if isinstance(browser_sec, dict):
                    vf = browser_sec.get("visual_fallback") or {}
                    if isinstance(vf, dict):
                        for k, v in vf.items():
                            if v is not None:
                                cfg[k] = v
                mb = data.get("model_backends") or {}
                if isinstance(mb, dict):
                    ls = mb.get("llama_swap") or {}
                    if isinstance(ls, dict) and ls.get("base_url") and "llama_swap_base_url" not in (browser_sec.get("visual_fallback") or {}):
                        cfg["llama_swap_base_url"] = str(ls["base_url"])
        except Exception as exc:  # noqa: BLE001
            logger.debug("Failed to parse jarvis.yaml visual_fallback: %s", exc)
    return cfg


def should_escalate_visual(
    interactive_dom_count: int,
    dom_failures: int = 0,
    *,
    config: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Return whether visual fallback should trigger under strict DOM+A11y-first rules."""
    cfg = config or load_visual_fallback_config()
    if not cfg.get("enabled", True):
        return {"escalate": False, "reason": "visual_fallback_disabled"}
    min_nodes = int(cfg.get("min_dom_nodes", 3))
    max_fails = int(cfg.get("max_dom_failures", 2))
    if interactive_dom_count < min_nodes:
        return {
            "escalate": True,
            "reason": f"sparse_dom ({interactive_dom_count} < {min_nodes} interactive nodes)",
        }
    if dom_failures >= max_fails:
        return {
            "escalate": True,
            "reason": f"repeated_dom_failures ({dom_failures} >= {max_fails})",
        }
    return {"escalate": False, "reason": "dom_a11y_sufficient"}


def select_onnx_providers() -> list[str]:
    """Python 3.15-safe ONNX Runtime execution provider selection."""
    try:
        import onnxruntime as ort

        avail = list(ort.get_available_providers())
    except Exception:  # noqa: BLE001
        return []
    if sys.version_info < (3, 15) and "DmlExecutionProvider" in avail:
        return ["DmlExecutionProvider", "CPUExecutionProvider"]
    if "CPUExecutionProvider" in avail:
        return ["CPUExecutionProvider"]
    return avail


def resize_screenshot_1280x720(image_bytes: bytes, *, width: int = 1280, height: int = 720) -> bytes:
    """Resize PNG/JPEG bytes to ``1280x720`` PNG for Tier 2/Tier 3 grounding."""
    if not image_bytes:
        return b""
    try:
        from PIL import Image

        with Image.open(io.BytesIO(image_bytes)) as img:
            rgb = img.convert("RGB")
            if rgb.size != (width, height):
                rgb = rgb.resize((width, height), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            rgb.save(buf, format="PNG")
            return buf.getvalue()
    except Exception:  # noqa: BLE001
        return image_bytes


def normalize_vlm_coords(
    raw_x: float,
    raw_y: float,
    *,
    width: int = 1280,
    height: int = 720,
    coord_space: str = "auto",
) -> tuple[float, float]:
    """Convert normalized ``0-1000`` or pixel coordinates into viewport ``(x, y)``."""
    x = float(raw_x)
    y = float(raw_y)
    is_norm = coord_space == "normalized_1000" or (
        coord_space == "auto" and 0.0 <= x <= 1000.0 and 0.0 <= y <= 1000.0 and (x <= 1000 and y <= 1000) and not (x > 1000 or y > 1000)
    )
    # Heuristic: if both <= 1000 and coord_space == "normalized_1000" (or <= 1.0), scale;
    # for "auto", treat values <= 1.0 as 0-1 normalized, else if explicitly normalized_1000 scale by /1000.
    if coord_space == "normalized_1000":
        return round((x / 1000.0) * width, 1), round((y / 1000.0) * height, 1)
    if 0.0 <= x <= 1.0 and 0.0 <= y <= 1.0:
        return round(x * width, 1), round(y * height, 1)
    if is_norm and coord_space == "normalized_1000":
        return round((x / 1000.0) * width, 1), round((y / 1000.0) * height, 1)
    return round(min(max(0.0, x), float(width)), 1), round(min(max(0.0, y), float(height)), 1)


def _find_tier2_onnx_model(detector: str) -> Optional[Path]:
    vision_dir = MODELS_DIR / "vision"
    if not vision_dir.is_dir():
        return None
    candidates = {
        "omniparser_onnx": ["icon_detect.onnx", "omniparser_icon_detect.onnx", "yolov8n.onnx", "yolov9e.onnx", "omniparser/icon_detect/model.onnx"],
        "vision_rfdetr": ["rf-detr-nano.onnx", "rfdetr.onnx", "vision_rfdetr.onnx"],
    }.get(detector, [])
    for name in candidates:
        p = vision_dir / name
        if p.is_file():
            return p
    return None


def _decode_yolo_boxes(output: Any, *, img_w: int, img_h: int, model_sz: int = 640, conf_thresh: float = 0.25, max_boxes: int = 40) -> list[dict[str, Any]]:
    import numpy as np

    arr = np.asarray(output, dtype=np.float32)
    if arr.ndim == 3:
        arr = arr[0]
    if arr.shape[0] < arr.shape[1]:
        arr = arr.T  # (8400, 5+)
    if arr.shape[1] < 5:
        return []
    confs = arr[:, 4:] if arr.shape[1] > 5 else arr[:, 4:5]
    scores = confs.max(axis=1)
    cls_ids = confs.argmax(axis=1)
    keep = np.where(scores >= conf_thresh)[0]
    if keep.size == 0:
        return []
    order = keep[np.argsort(-scores[keep])]
    sx = float(img_w) / float(model_sz)
    sy = float(img_h) / float(model_sz)
    boxes: list[dict[str, Any]] = []
    for idx in order:
        cx, cy, w, h = arr[idx, :4]
        x1 = max(0.0, (cx - w / 2.0) * sx)
        y1 = max(0.0, (cy - h / 2.0) * sy)
        bw = max(1.0, w * sx)
        bh = max(1.0, h * sy)
        # Simple center-distance suppression to avoid duplicate overlapping detections
        vx = round(x1 + bw / 2.0, 1)
        vy = round(y1 + bh / 2.0, 1)
        if any(abs(vx - b["x"]) < 14 and abs(vy - b["y"]) < 14 for b in boxes):
            continue
        boxes.append({
            "box_id": f"b{len(boxes) + 1}",
            "label": "icon" if arr.shape[1] == 5 else f"cls_{int(cls_ids[idx])}",
            "x": vx,
            "y": vy,
            "w": round(bw, 1),
            "h": round(bh, 1),
            "conf": round(float(scores[idx]), 3),
        })
        if len(boxes) >= max_boxes:
            break
    return boxes


def _decode_rfdetr_boxes(dets: Any, labels: Any, *, img_w: int, img_h: int, conf_thresh: float = 0.30, max_boxes: int = 40) -> list[dict[str, Any]]:
    import numpy as np

    d = np.asarray(dets, dtype=np.float32)
    l = np.asarray(labels, dtype=np.float32)
    if d.ndim == 3:
        d = d[0]
    if l.ndim == 3:
        l = l[0]
    probs = 1.0 / (1.0 + np.exp(-np.clip(l, -30.0, 30.0)))
    scores = probs.max(axis=1)
    cls_ids = probs.argmax(axis=1)
    keep = np.where(scores >= conf_thresh)[0]
    if keep.size == 0:
        return []
    order = keep[np.argsort(-scores[keep])]
    boxes: list[dict[str, Any]] = []
    for idx in order[:max_boxes]:
        cx, cy, w, h = d[idx, :4]
        boxes.append({
            "box_id": f"b{len(boxes) + 1}",
            "label": f"obj_{int(cls_ids[idx])}",
            "x": round(float(cx) * img_w, 1),
            "y": round(float(cy) * img_h, 1),
            "w": round(float(w) * img_w, 1),
            "h": round(float(h) * img_h, 1),
            "conf": round(float(scores[idx]), 3),
        })
    return boxes


def run_tier2_som_onnx(
    image_bytes: bytes,
    *,
    config: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Run Tier 2 Set-of-Marks ONNX detector (0 LLM swap), skipping gracefully if weights absent."""
    cfg = config or load_visual_fallback_config()
    detector = str(cfg.get("tier2_detector") or "omniparser_onnx").strip().lower()
    if detector == "disabled":
        return {"ok": False, "tier": 2, "detector": "disabled", "skipped": True, "reason": "tier2_detector=disabled", "boxes": []}

    providers = select_onnx_providers()
    if not providers:
        return {"ok": False, "tier": 2, "detector": detector, "available": False, "skipped": True, "reason": "onnxruntime not installed", "boxes": []}

    model_path = _find_tier2_onnx_model(detector)
    if model_path is None:
        return {
            "ok": False,
            "tier": 2,
            "detector": detector,
            "available": False,
            "skipped": True,
            "providers": providers,
            "reason": f"optional Tier 2 ONNX weights for {detector!r} not found under {MODELS_DIR / 'vision'}",
            "boxes": [],
        }

    # Weights present: load ONNX session with Python 3.15-safe providers
    try:
        import numpy as np
        import onnxruntime as ort
        from PIL import Image

        img_w = int(cfg.get("screenshot_width", 1280))
        img_h = int(cfg.get("screenshot_height", 720))
        sess = ort.InferenceSession(str(model_path), providers=providers)
        inp_meta = sess.get_inputs()[0]
        inp_shape = inp_meta.shape
        target_h = int(inp_shape[2]) if len(inp_shape) >= 4 and isinstance(inp_shape[2], int) else 640
        target_w = int(inp_shape[3]) if len(inp_shape) >= 4 and isinstance(inp_shape[3], int) else 640

        boxes: list[dict[str, Any]] = []
        if image_bytes:
            resized = resize_screenshot_1280x720(image_bytes, width=img_w, height=img_h)
            with Image.open(io.BytesIO(resized)) as im:
                rgb = im.convert("RGB").resize((target_w, target_h), Image.Resampling.BILINEAR)
                arr = np.asarray(rgb, dtype=np.float32) / 255.0
                if detector == "vision_rfdetr":
                    mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
                    std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
                    arr = (arr - mean) / std
                tensor = np.transpose(arr, (2, 0, 1))[None, ...].astype(np.float32)
            outs = sess.run(None, {inp_meta.name: tensor})
            if detector == "vision_rfdetr" and len(outs) >= 2:
                boxes = _decode_rfdetr_boxes(outs[0], outs[1], img_w=img_w, img_h=img_h)
            elif outs:
                boxes = _decode_yolo_boxes(outs[0], img_w=img_w, img_h=img_h, model_sz=target_w)

        return {
            "ok": True,
            "tier": 2,
            "detector": detector,
            "providers": sess.get_providers(),
            "model_path": str(model_path),
            "box_count": len(boxes),
            "boxes": boxes,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "tier": 2,
            "detector": detector,
            "available": False,
            "skipped": True,
            "reason": f"tier2 ONNX error: {exc}",
            "boxes": [],
        }


def run_tier3_vlm(
    image_bytes: bytes,
    query: str,
    *,
    config: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Run Tier 3 swappable 1B-4B Vulkan GGUF VLM via ``llama-swap`` (1280x720, max_tokens=512)."""
    cfg = config or load_visual_fallback_config()
    model_id = str(cfg.get("tier3_vlm_model") or "vision_vlm").strip()
    if not model_id or model_id == "disabled":
        return {"ok": False, "tier": 3, "skipped": True, "reason": "tier3_vlm_model disabled"}

    base_url = str(cfg.get("llama_swap_base_url") or "http://127.0.0.1:8080/v1").rstrip("/")
    width = int(cfg.get("screenshot_width", 1280))
    height = int(cfg.get("screenshot_height", 720))
    max_tokens = min(512, int(cfg.get("max_tokens", 512)))

    resized = resize_screenshot_1280x720(image_bytes, width=width, height=height)
    b64 = base64.b64encode(resized).decode("ascii")
    payload = {
        "model": model_id,
        "max_tokens": max_tokens,
        "temperature": 0.0,
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": (
                            f"Locate the UI target for: {query}. "
                            'Respond ONLY with JSON {"x": <0-1000>, "y": <0-1000>, "label": "..."} '
                            "in 0-1000 normalized coordinates."
                        ),
                    },
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                ],
            }
        ],
    }

    req = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=180.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        content = str((((data.get("choices") or [{}])[0].get("message") or {}).get("content")) or "")
        m = _XY_JSON_RE.search(content) or _XY_PAIR_RE.search(content)
        if not m:
            return {"ok": False, "tier": 3, "model": model_id, "error": f"VLM returned no coordinates: {content[:160]}"}
        vx, vy = normalize_vlm_coords(float(m.group(1)), float(m.group(2)), width=width, height=height, coord_space="normalized_1000")
        return {"ok": True, "tier": 3, "model": model_id, "x": vx, "y": vy, "raw": content[:200]}
    except urllib.error.HTTPError as exc:
        return {
            "ok": False,
            "tier": 3,
            "model": model_id,
            "available": False,
            "skipped": True,
            "reason": f"llama-swap VLM slot {model_id!r} unavailable (HTTP {exc.code})",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "tier": 3,
            "model": model_id,
            "available": False,
            "skipped": True,
            "reason": f"llama-swap VLM error: {exc}",
        }


async def escalate_visual_grounding(
    page: Any,
    *,
    query: str = "",
    interactive_dom_count: int = 0,
    dom_failures: int = 0,
    config: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Config-driven Tier 2 -> Tier 3 escalating visual fallback router."""
    cfg = config or load_visual_fallback_config()
    gate = should_escalate_visual(interactive_dom_count, dom_failures, config=cfg)
    if not gate["escalate"]:
        return {"ok": False, "escalated": False, "reason": gate["reason"]}

    img_bytes = b""
    if page is not None and hasattr(page, "screenshot"):
        try:
            img_bytes = await page.screenshot(type="png")
        except Exception:  # noqa: BLE001
            img_bytes = b""

    tier2 = run_tier2_som_onnx(img_bytes, config=cfg)
    if tier2.get("ok") and tier2.get("boxes"):
        return {"ok": True, "escalated": True, "trigger": gate["reason"], "tier_used": 2, "tier2": tier2}

    tier3: Optional[dict[str, Any]] = None
    if query:
        tier3 = run_tier3_vlm(img_bytes, query, config=cfg)
        if tier3.get("ok"):
            return {"ok": True, "escalated": True, "trigger": gate["reason"], "tier_used": 3, "tier2": tier2, "tier3": tier3}

    return {
        "ok": False,
        "escalated": True,
        "trigger": gate["reason"],
        "tier2": tier2,
        "tier3": tier3,
        "config": {
            "tier2_detector": cfg.get("tier2_detector"),
            "tier3_vlm_model": cfg.get("tier3_vlm_model"),
        },
        "reason": "visual fallback triggered; optional Tier 2/Tier 3 weights unavailable or no target matched",
    }

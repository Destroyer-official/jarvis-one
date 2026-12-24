"""Training-free GroundCascade visual grounding & UFO^2 UIA/Vision fusion (Phase G).

Implements:
  * **UFO^2 Deduplication Rule** (`fuse_uia_and_vision`): computes overlap between
    every visual detection (`YOLO26n` / `OmniParser`) and labeled UIA control rects;
    discards any visual detection with `>10%` overlap so semantic UIA takes priority.
  * **Selective `GroundCascade` Controller** (arXiv:2611.13177, training-free):
      - Stage 1 (Context -> Detail): predict `p_C` on window (`<=768 px`), crop Detail
        (`<=512 px`) around `p_C`, predict `p_D` mapped to full window. If Euclidean
        distance `dist(p_C, p_D) <= tau_s` (default 4% of diagonal), return `p_D`.
      - Stage 2 (Selective Second Opinion): ONLY on disagreement (`> tau_s`), check
        nearest `OmniParser`/`VisualSkill` candidate: pick whichever of `p_D`/`p_C`
        it corroborates (preserving `p_C` when zoom hid panel context!), else return
        `uncertain=True` instead of blind-clicking.
"""

from __future__ import annotations

import base64
import json
import math
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Sequence

import httpx
import numpy as np

try:
    import cv2  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - optional on headless CI without OpenCV
    cv2 = None  # type: ignore[assignment]

from .live_vision_bus import crop_for_vision
from .uia_delta import UIAControl

DEFAULT_LLAMA_SWAP_URL = "http://127.0.0.1:8080/v1/chat/completions"
NORM_DIAG = math.sqrt(2.0)  # diagonal of [0,1]x[0,1]


@dataclass(frozen=True)
class BoxElement:
    source: str  # uia | omniparser | yolo26n | visual_skill
    label: str
    bbox_norm: tuple[float, float, float, float]  # (x, y, w, h)
    confidence: float = 1.0
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def center_norm(self) -> tuple[float, float]:
        x, y, w, h = self.bbox_norm
        return (x + w * 0.5, y + h * 0.5)


@dataclass
class FusionResult:
    elements: list[BoxElement]
    uia_count: int
    vision_input_count: int
    vision_kept: int
    vision_deduped: int

    @property
    def dedup_rate(self) -> float:
        return (self.vision_deduped / self.vision_input_count) if self.vision_input_count > 0 else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "total": len(self.elements),
            "uia_count": self.uia_count,
            "vision_input_count": self.vision_input_count,
            "vision_kept": self.vision_kept,
            "vision_deduped": self.vision_deduped,
            "dedup_rate": round(self.dedup_rate, 4),
        }


def _rect_intersection_area(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    ax1, ay1, aw, ah = a
    bx1, by1, bw, bh = b
    ix1 = max(ax1, bx1)
    iy1 = max(ay1, by1)
    ix2 = min(ax1 + aw, bx1 + bw)
    iy2 = min(ay1 + ah, by1 + bh)
    if ix2 <= ix1 or iy2 <= iy1:
        return 0.0
    return (ix2 - ix1) * (iy2 - iy1)


def _overlap_fraction_of_visual(vis_box: tuple[float, float, float, float], uia_box: tuple[float, float, float, float]) -> float:
    vis_area = max(1e-9, vis_box[2] * vis_box[3])
    return _rect_intersection_area(vis_box, uia_box) / vis_area


def _uia_ctrl_to_norm_box(ctrl: UIAControl, screen_bounds: tuple[int, int, int, int]) -> tuple[float, float, float, float]:
    left, top, width, height = screen_bounds
    w = max(1.0, float(width))
    h = max(1.0, float(height))
    l, t, r, b = ctrl.rect_px
    x1 = max(0.0, min(1.0, (l - left) / w))
    y1 = max(0.0, min(1.0, (t - top) / h))
    x2 = max(x1, min(1.0, (r - left) / w))
    y2 = max(y1, min(1.0, (b - top) / h))
    return (x1, y1, max(0.002, x2 - x1), max(0.002, y2 - y1))


def fuse_uia_and_vision(
    uia_controls: Sequence[UIAControl],
    vision_detections: Sequence[BoxElement],
    *,
    screen_bounds: tuple[int, int, int, int] = (0, 0, 1920, 1080),
    overlap_threshold: float = 0.10,
) -> FusionResult:
    """Fuse UIA semantic boxes with visual detections under the UFO^2 >10% dedup rule."""
    uia_elements: list[BoxElement] = []
    uia_boxes: list[tuple[float, float, float, float]] = []
    for c in uia_controls:
        b = _uia_ctrl_to_norm_box(c, screen_bounds)
        uia_boxes.append(b)
        uia_elements.append(
            BoxElement(
                source="uia",
                label=c.name or c.automation_id or c.control_type,
                bbox_norm=b,
                confidence=1.0,
                metadata={"control_type": c.control_type, "automation_id": c.automation_id},
            )
        )

    kept: list[BoxElement] = []
    deduped = 0
    for det in vision_detections:
        max_ov = max((_overlap_fraction_of_visual(det.bbox_norm, ub) for ub in uia_boxes), default=0.0)
        if max_ov > overlap_threshold:
            deduped += 1
            continue
        kept.append(det)

    return FusionResult(
        elements=uia_elements + kept,
        uia_count=len(uia_elements),
        vision_input_count=len(vision_detections),
        vision_kept=len(kept),
        vision_deduped=deduped,
    )


@dataclass(frozen=True)
class CascadeResult:
    ok: bool
    uncertain: bool
    stage: str  # stage1_fast_path | stage2_detail_confirmed | stage2_context_preserved
    # Also: stage2_uncertain | grounding_failed
    point_norm: Optional[tuple[float, float]]
    p_context: Optional[tuple[float, float]]
    p_detail: Optional[tuple[float, float]]
    dist_ratio: float
    tau_s: float
    second_opinion: Optional[tuple[float, float]] = None
    highlight_region: Optional[tuple[float, float, float, float]] = None
    error: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "uncertain": self.uncertain,
            "stage": self.stage,
            "point_norm": [round(self.point_norm[0], 4), round(self.point_norm[1], 4)] if self.point_norm else None,
            "p_context": (
                [round(self.p_context[0], 4), round(self.p_context[1], 4)] if self.p_context else None
            ),
            "p_detail": (
                [round(self.p_detail[0], 4), round(self.p_detail[1], 4)] if self.p_detail else None
            ),
            "dist_ratio": round(self.dist_ratio, 4),
            "tau_s": self.tau_s,
            "second_opinion": [round(self.second_opinion[0], 4), round(self.second_opinion[1], 4)] if self.second_opinion else None,
            "highlight_region": [round(v, 4) for v in self.highlight_region] if self.highlight_region else None,
            "error": self.error,
        }


def _validated_point(point: Any, *, label: str) -> tuple[float, float]:
    if not isinstance(point, (tuple, list)) or len(point) != 2:
        raise ValueError(f"{label} must contain exactly two coordinates")
    if any(
        isinstance(value, bool) or not isinstance(value, (int, float, np.number))
        for value in point
    ):
        raise ValueError(f"{label} coordinates must be numeric")
    try:
        x, y = float(point[0]), float(point[1])
    except (OverflowError, TypeError, ValueError) as exc:
        raise ValueError(f"{label} coordinates must be finite numbers") from exc
    if not math.isfinite(x) or not math.isfinite(y):
        raise ValueError(f"{label} coordinates must be finite")
    if not 0.0 <= x <= 1.0 or not 0.0 <= y <= 1.0:
        raise ValueError(f"{label} coordinates must be within [0, 1]")
    return x, y


def _norm_dist_ratio(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1]) / NORM_DIAG


class GroundCascade:
    """Selective Context -> Detail visual grounder with conflict-only second opinion."""

    def __init__(
        self,
        *,
        tau_s: float = 0.04,  # 4% of window diagonal
        context_max_px: int = 768,
        detail_max_px: int = 512,
        detail_half_norm: float = 0.18,
    ) -> None:
        self.tau_s = float(tau_s)
        self.context_max_px = int(context_max_px)
        self.detail_max_px = int(detail_max_px)
        self.detail_half_norm = float(detail_half_norm)

    def ground(
        self,
        frame_bgr: np.ndarray,
        query: str,
        *,
        context_fn: Callable[[np.ndarray, str], tuple[float, float]],
        detail_fn: Callable[[np.ndarray, str], tuple[float, float]],
        second_opinion_candidates: Sequence[tuple[float, float]] = (),
        second_opinion_fn: Optional[Callable[[np.ndarray, str], Optional[tuple[float, float]]]] = None,
    ) -> CascadeResult:
        def failed(error: Exception) -> CascadeResult:
            return CascadeResult(
                ok=False,
                uncertain=True,
                stage="grounding_failed",
                point_norm=None,
                p_context=None,
                p_detail=None,
                dist_ratio=0.0,
                tau_s=self.tau_s,
                error=f"grounding_failed: {error}",
            )

        # Stage 1a: Context pass (<= 768 px)
        ctx_img = crop_for_vision(frame_bgr, None, max_size=self.context_max_px, pad_norm=0.0)
        try:
            p_c = _validated_point(context_fn(ctx_img, query), label="context")
        except Exception as exc:  # noqa: BLE001
            return failed(exc)
        cx, cy = p_c

        # Stage 1b: Detail crop centered around p_C (<= 512 px)
        r = self.detail_half_norm
        rx1 = max(0.0, cx - r)
        ry1 = max(0.0, cy - r)
        rx2 = min(1.0, cx + r)
        ry2 = min(1.0, cy + r)
        rw, rh = max(0.05, rx2 - rx1), max(0.05, ry2 - ry1)
        det_img = crop_for_vision(frame_bgr, (rx1, ry1, rw, rh), max_size=self.detail_max_px, pad_norm=0.0)

        try:
            dlx, dly = _validated_point(detail_fn(det_img, query), label="detail")
        except Exception as exc:  # noqa: BLE001
            return failed(exc)
        # Map Detail local coord back into full window normalized space
        p_d = (rx1 + dlx * rw, ry1 + dly * rh)

        dist_ratio = _norm_dist_ratio(p_c, p_d)
        if dist_ratio <= self.tau_s:
            return CascadeResult(
                ok=True,
                uncertain=False,
                stage="stage1_fast_path",
                point_norm=p_d,
                p_context=p_c,
                p_detail=p_d,
                dist_ratio=dist_ratio,
                tau_s=self.tau_s,
            )

        # Stage 2: Disagreement (> tau_s) -> Selective second opinion (OmniParser / VisualSkill)
        p_so: Optional[tuple[float, float]] = None
        if second_opinion_fn is not None:
            try:
                opinion = second_opinion_fn(frame_bgr, query)
                p_so = _validated_point(opinion, label="second opinion") if opinion is not None else None
            except Exception as exc:  # noqa: BLE001
                return failed(exc)
        if p_so is None and second_opinion_candidates:
            # Pick nearest candidate to either p_C or p_D
            candidates = []
            for candidate in second_opinion_candidates:
                try:
                    candidates.append(_validated_point(candidate, label="second-opinion candidate"))
                except (TypeError, ValueError):
                    continue
            if candidates:
                p_so = min(candidates, key=lambda pt: min(_norm_dist_ratio(pt, p_c), _norm_dist_ratio(pt, p_d)))

        if p_so is not None:
            d_c = _norm_dist_ratio(p_so, p_c)
            d_d = _norm_dist_ratio(p_so, p_d)
            agree_tol = self.tau_s * 1.5
            if d_d <= agree_tol and d_d < d_c:
                return CascadeResult(
                    ok=True,
                    uncertain=False,
                    stage="stage2_detail_confirmed",
                    point_norm=p_d,
                    p_context=p_c,
                    p_detail=p_d,
                    dist_ratio=dist_ratio,
                    tau_s=self.tau_s,
                    second_opinion=p_so,
                )
            if d_c <= agree_tol and d_c <= d_d:
                # Zoom spoiled surrounding panel context -> preserve Context prediction p_C!
                return CascadeResult(
                    ok=True,
                    uncertain=False,
                    stage="stage2_context_preserved",
                    point_norm=p_c,
                    p_context=p_c,
                    p_detail=p_d,
                    dist_ratio=dist_ratio,
                    tau_s=self.tau_s,
                    second_opinion=p_so,
                )

        # Both disagree -> highlight uncertain region instead of blind-clicking!
        hx1 = max(0.0, min(p_c[0], p_d[0]) - 0.04)
        hy1 = max(0.0, min(p_c[1], p_d[1]) - 0.04)
        hx2 = min(1.0, max(p_c[0], p_d[0]) + 0.04)
        hy2 = min(1.0, max(p_c[1], p_d[1]) + 0.04)
        return CascadeResult(
            ok=False,
            uncertain=True,
            stage="stage2_uncertain",
            point_norm=None,
            p_context=p_c,
            p_detail=p_d,
            dist_ratio=dist_ratio,
            tau_s=self.tau_s,
            second_opinion=p_so,
            highlight_region=(hx1, hy1, hx2 - hx1, hy2 - hy1),
        )


def query_vlm_point_local(
    img_bgr: np.ndarray,
    query: str,
    *,
    endpoint: str = DEFAULT_LLAMA_SWAP_URL,
    model: str = "vision_vlm",
    timeout_s: float = 90.0,
) -> tuple[float, float]:
    """Query local LFM3-VL-2B on llama-swap (:8080) for a normalized (x, y) target point."""
    if cv2 is not None:
        ok, buf = cv2.imencode(".jpg", img_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
        if not ok:
            raise RuntimeError("JPEG encode failed")
        b64 = base64.b64encode(buf.tobytes()).decode("ascii")
    else:
        import io  # noqa: PLC0415
        from PIL import Image  # noqa: PLC0415

        bio = io.BytesIO()
        Image.fromarray(img_bgr[:, :, ::-1]).save(bio, format="JPEG", quality=85)
        b64 = base64.b64encode(bio.getvalue()).decode("ascii")
    payload = {
        "model": model,
        "temperature": 0.0,
        "max_tokens": 48,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                    {"type": "text", "text": f'Return ONLY JSON {{"x":0.5,"y":0.5}} for the center of: {query}'},
                ],
            }
        ],
    }
    with httpx.Client(timeout=timeout_s) as client:
        resp = client.post(endpoint, json=payload)
        resp.raise_for_status()
        txt = str(resp.json()["choices"][0]["message"]["content"] or "")
    m = re.search(r"\{[^}]*\}", txt)
    if not m:
        raise ValueError("Unparseable VLM coordinate response")
    try:
        obj = json.loads(m.group(0))
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        raise ValueError("Invalid JSON in VLM coordinate response") from exc
    if not isinstance(obj, dict) or "x" not in obj or "y" not in obj:
        raise ValueError("VLM coordinate response must include x and y")
    return _validated_point((obj["x"], obj["y"]), label="VLM")

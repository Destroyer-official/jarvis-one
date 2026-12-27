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

import asyncio
import base64
import json
import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, Sequence
from urllib.parse import urlparse, urlunparse

import httpx
import numpy as np

try:
    import cv2  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - optional on headless CI without OpenCV
    cv2 = None  # type: ignore[assignment]

from jarvis_one.platform.paths import MODELS_DIR

from .live_vision_bus import crop_for_vision
from .uia_delta import UIAControl

DEFAULT_LLAMA_SWAP_URL = "http://127.0.0.1:8080/v1/chat/completions"
DEFAULT_FARA_MODEL_DIR = MODELS_DIR / "vision" / "fara1.5-4b"
DEFAULT_FARA_MODEL_HINTS = ("fara1.5-4b", "fara-1.5-4b", "fara1.5", "fara")
DEFAULT_FALLBACK_VLM = "vision_vlm"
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
    grounder_backend: Optional[str] = None
    omniparser_proposals: int = 0
    fara_used: bool = False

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
            "grounder_backend": self.grounder_backend,
            "omniparser_proposals": self.omniparser_proposals,
            "fara_used": self.fara_used,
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
        context_fn: Optional[Callable[[np.ndarray, str], tuple[float, float]]] = None,
        detail_fn: Optional[Callable[[np.ndarray, str], tuple[float, float]]] = None,
        fara_fn: Optional[Callable[[np.ndarray, str], tuple[float, float]]] = None,
        omniparser_fn: Optional[Callable[..., dict[str, Any]]] = None,
        use_omniparser_proposals: bool = False,
        second_opinion_candidates: Sequence[tuple[float, float]] = (),
        second_opinion_fn: Optional[Callable[[np.ndarray, str], Optional[tuple[float, float]]]] = None,
    ) -> CascadeResult:
        def failed(error: Exception, *, backend: Optional[str] = None) -> CascadeResult:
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
                grounder_backend=backend,
                omniparser_proposals=proposal_count,
                fara_used=fara_used,
            )

        proposal_count = 0
        fara_used = False
        grounder_backend = "vlm"
        merged_candidates = list(second_opinion_candidates)

        if (use_omniparser_proposals or omniparser_fn is not None) and not merged_candidates:
            proposal_res = propose_regions_with_omniparser(
                frame_bgr,
                query=query,
                omniparser_fn=omniparser_fn,
            )
            if proposal_res.get("available"):
                omni_cands = list(proposal_res.get("candidates_norm") or ())
                proposal_count = len(omni_cands)
                merged_candidates.extend(omni_cands)

        if fara_fn is None and (context_fn is None or detail_fn is None):
            return failed(ValueError("context_fn and detail_fn are required when fara_fn is not provided"))

        # Stage 1a: Context pass (<= 768 px) — prefer optional Fara1.5-4B slot
        ctx_img = crop_for_vision(frame_bgr, None, max_size=self.context_max_px, pad_norm=0.0)
        p_c: Optional[tuple[float, float]] = None
        if fara_fn is not None:
            try:
                p_c = _validated_point(fara_fn(ctx_img, query), label="fara context")
                fara_used = True
                grounder_backend = "fara1.5-4b"
            except Exception as exc:  # noqa: BLE001
                if context_fn is None:
                    return failed(exc, backend="fara1.5-4b")
                grounder_backend = "vlm_fallback"
        if p_c is None:
            assert context_fn is not None
            try:
                p_c = _validated_point(context_fn(ctx_img, query), label="context")
            except Exception as exc:  # noqa: BLE001
                return failed(exc, backend=grounder_backend)
        cx, cy = p_c

        # Stage 1b: Detail crop centered around p_C (<= 512 px)
        r = self.detail_half_norm
        rx1 = max(0.0, cx - r)
        ry1 = max(0.0, cy - r)
        rx2 = min(1.0, cx + r)
        ry2 = min(1.0, cy + r)
        rw, rh = max(0.05, rx2 - rx1), max(0.05, ry2 - ry1)
        det_img = crop_for_vision(frame_bgr, (rx1, ry1, rw, rh), max_size=self.detail_max_px, pad_norm=0.0)

        detail_pt: Optional[tuple[float, float]] = None
        if fara_used and fara_fn is not None:
            try:
                detail_pt = _validated_point(fara_fn(det_img, query), label="fara detail")
            except Exception as exc:  # noqa: BLE001
                if detail_fn is None:
                    return failed(exc, backend="fara1.5-4b")
                fara_used = False
                grounder_backend = "vlm_fallback"
        if detail_pt is None:
            active_detail_fn = detail_fn if detail_fn is not None else fara_fn
            assert active_detail_fn is not None
            try:
                detail_pt = _validated_point(active_detail_fn(det_img, query), label="detail")
            except Exception as exc:  # noqa: BLE001
                return failed(exc, backend=grounder_backend)
        dlx, dly = detail_pt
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
                grounder_backend=grounder_backend,
                omniparser_proposals=proposal_count,
                fara_used=fara_used,
            )

        # Stage 2: Disagreement (> tau_s) -> Selective second opinion (OmniParser / VisualSkill)
        p_so: Optional[tuple[float, float]] = None
        if second_opinion_fn is not None:
            try:
                opinion = second_opinion_fn(frame_bgr, query)
                p_so = _validated_point(opinion, label="second opinion") if opinion is not None else None
            except Exception as exc:  # noqa: BLE001
                return failed(exc, backend=grounder_backend)
        if p_so is None and merged_candidates:
            # Pick nearest candidate to either p_C or p_D
            candidates = []
            for candidate in merged_candidates:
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
                    grounder_backend=grounder_backend,
                    omniparser_proposals=proposal_count,
                    fara_used=fara_used,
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
                    grounder_backend=grounder_backend,
                    omniparser_proposals=proposal_count,
                    fara_used=fara_used,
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
            grounder_backend=grounder_backend,
            omniparser_proposals=proposal_count,
            fara_used=fara_used,
        )


def _encode_frame_jpeg_b64(img_bgr: np.ndarray, *, quality: int = 85) -> str:
    if cv2 is not None:
        ok, buf = cv2.imencode(".jpg", img_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
        if not ok:
            raise RuntimeError("JPEG encode failed")
        return base64.b64encode(buf.tobytes()).decode("ascii")
    import io  # noqa: PLC0415
    from PIL import Image  # noqa: PLC0415

    bio = io.BytesIO()
    Image.fromarray(img_bgr[:, :, ::-1]).save(bio, format="JPEG", quality=quality)
    return base64.b64encode(bio.getvalue()).decode("ascii")


def _models_url_from_chat_endpoint(endpoint: str) -> str:
    parsed = urlparse(endpoint)
    path = parsed.path or ""
    if path.endswith("/chat/completions"):
        new_path = path[: -len("/chat/completions")] + "/models"
    elif path.endswith("/v1"):
        new_path = path + "/models"
    else:
        new_path = "/v1/models"
    return urlunparse((parsed.scheme, parsed.netloc, new_path, "", "", ""))


def probe_fara_availability(
    *,
    endpoint: str | None = None,
    model_dir: Path | str | None = None,
    check_llama_swap: bool = True,
    timeout_s: float = 1.5,
) -> dict[str, Any]:
    """Check whether optional ``Fara1.5-4B`` grounding is available locally.

    Checks env overrides (``JARVIS_FARA_MODEL``, ``JARVIS_FARA_MODEL_PATH``,
    ``JARVIS_FARA_ENDPOINT``), local files under ``models/vision/fara1.5-4b``,
    and the ``llama-swap`` ``/v1/models`` list. Never downloads weights and
    reports ``available: false`` honestly when absent.
    """
    env_endpoint = os.environ.get("JARVIS_FARA_ENDPOINT", "").strip()
    env_model = os.environ.get("JARVIS_FARA_MODEL", "").strip()
    env_path = os.environ.get("JARVIS_FARA_MODEL_PATH", "").strip()

    target_endpoint = endpoint or env_endpoint or DEFAULT_LLAMA_SWAP_URL
    target_dir = Path(model_dir or env_path or DEFAULT_FARA_MODEL_DIR)

    local_ggufs = sorted(target_dir.glob("*.gguf")) if target_dir.is_dir() else []
    local_has_mmproj = any("mmproj" in p.name.lower() for p in local_ggufs)
    local_has_main = any("mmproj" not in p.name.lower() for p in local_ggufs)
    local_has_config = (target_dir / "config.json").is_file()
    local_files_present = (local_has_main and local_has_mmproj) or local_has_config

    llama_swap_loaded = False
    detected_model: str | None = None
    llama_swap_error: str | None = None
    if check_llama_swap:
        models_url = _models_url_from_chat_endpoint(target_endpoint)
        try:
            with httpx.Client(timeout=timeout_s) as client:
                resp = client.get(models_url)
                resp.raise_for_status()
                payload = resp.json()
            ids = [
                str(item.get("id", ""))
                for item in (payload.get("data") or [])
                if isinstance(item, dict) and item.get("id")
            ]
            if env_model and env_model in ids:
                detected_model = env_model
                llama_swap_loaded = True
            else:
                for mid in ids:
                    low = mid.lower()
                    if any(hint in low for hint in DEFAULT_FARA_MODEL_HINTS):
                        detected_model = mid
                        llama_swap_loaded = True
                        break
        except Exception as exc:  # noqa: BLE001
            llama_swap_error = f"llama-swap probe failed ({models_url}): {exc}"

    if llama_swap_loaded and detected_model:
        return {
            "available": True,
            "backend": "fara1.5-4b",
            "model": detected_model,
            "endpoint": target_endpoint,
            "local_path": str(target_dir),
            "local_files_present": local_files_present,
            "llama_swap_loaded": True,
            "reason": None,
            "fallback_model": DEFAULT_FALLBACK_VLM,
        }

    if local_files_present:
        reason = (
            f"Fara1.5-4B weights found at {target_dir}, but no Fara model is "
            "served by llama-swap yet"
        )
        if llama_swap_error:
            reason = f"{reason} ({llama_swap_error})"
        return {
            "available": False,
            "backend": "local_files_unloaded",
            "model": env_model or None,
            "endpoint": target_endpoint,
            "local_path": str(target_dir),
            "local_files_present": True,
            "llama_swap_loaded": False,
            "reason": reason,
            "fallback_model": DEFAULT_FALLBACK_VLM,
        }

    reason = (
        f"Fara1.5-4B weights not found at {target_dir} and no Fara model is "
        "listed on llama-swap; falling back to installed LFM3-VL-2B / Qwen3VL-2B"
    )
    if llama_swap_error:
        reason = f"{reason} ({llama_swap_error})"
    return {
        "available": False,
        "backend": None,
        "model": env_model or None,
        "endpoint": target_endpoint,
        "local_path": str(target_dir),
        "local_files_present": False,
        "llama_swap_loaded": False,
        "reason": reason,
        "fallback_model": DEFAULT_FALLBACK_VLM,
    }


def _parse_grounding_point_text(txt: str, *, label: str) -> tuple[float, float]:
    """Parse ``{"x": 0.5, "y": 0.5}`` or Fara ``{"coordinate": [x, y]}`` JSON."""
    m = re.search(r"\{[^}]*\}", txt)
    if not m:
        raise ValueError(f"Unparseable {label} coordinate response")
    try:
        obj = json.loads(m.group(0))
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        raise ValueError(f"Invalid JSON in {label} coordinate response") from exc
    if not isinstance(obj, dict):
        raise ValueError(f"{label} coordinate response must be a JSON object")
    if "x" in obj and "y" in obj:
        return _validated_point((obj["x"], obj["y"]), label=label)
    coord = obj.get("coordinate")
    if isinstance(coord, list) and len(coord) == 2:
        raw_x, raw_y = coord[0], coord[1]
        if (
            not isinstance(raw_x, bool)
            and not isinstance(raw_y, bool)
            and isinstance(raw_x, (int, float))
            and isinstance(raw_y, (int, float))
        ):
            if 1.0 < max(float(raw_x), float(raw_y)) <= 1000.0 and min(float(raw_x), float(raw_y)) >= 0.0:
                return _validated_point((float(raw_x) / 1000.0, float(raw_y) / 1000.0), label=label)
            return _validated_point((float(raw_x), float(raw_y)), label=label)
    raise ValueError(f"{label} coordinate response must include x and y")


def query_vlm_point_local(
    img_bgr: np.ndarray,
    query: str,
    *,
    endpoint: str = DEFAULT_LLAMA_SWAP_URL,
    model: str = "vision_vlm",
    timeout_s: float = 90.0,
) -> tuple[float, float]:
    """Query local LFM3-VL-2B on llama-swap (:8080) for a normalized (x, y) target point."""
    b64 = _encode_frame_jpeg_b64(img_bgr, quality=85)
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
    return _parse_grounding_point_text(txt, label="VLM")


def query_fara_point_local(
    img_bgr: np.ndarray,
    query: str,
    *,
    endpoint: str = DEFAULT_LLAMA_SWAP_URL,
    model: str = "fara1.5-4b",
    timeout_s: float = 90.0,
) -> tuple[float, float]:
    """Query optional local ``Fara1.5-4B`` on llama-swap for a normalized (x, y) point."""
    b64 = _encode_frame_jpeg_b64(img_bgr, quality=85)
    payload = {
        "model": model,
        "temperature": 0.0,
        "max_tokens": 64,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                    {
                        "type": "text",
                        "text": (
                            'Locate the exact clickable center for the target UI element. '
                            'Return ONLY JSON {"x":0.5,"y":0.5} with normalized [0,1] '
                            f"coordinates for: {query}"
                        ),
                    },
                ],
            }
        ],
    }
    with httpx.Client(timeout=timeout_s) as client:
        resp = client.post(endpoint, json=payload)
        resp.raise_for_status()
        txt = str(resp.json()["choices"][0]["message"]["content"] or "")
    return _parse_grounding_point_text(txt, label="Fara1.5-4B")


def resolve_grounding_point_fn(
    *,
    endpoint: str = DEFAULT_LLAMA_SWAP_URL,
    fara_fn: Optional[Callable[[np.ndarray, str], tuple[float, float]]] = None,
    vlm_fn: Optional[Callable[[np.ndarray, str], tuple[float, float]]] = None,
    model_dir: Path | str | None = None,
    check_llama_swap: bool = True,
) -> tuple[Callable[[np.ndarray, str], tuple[float, float]], dict[str, Any]]:
    """Select the best available point-grounding callable with honest fallback.

    Priority: explicit ``fara_fn`` -> live ``Fara1.5-4B`` on ``llama-swap`` ->
    explicit ``vlm_fn`` or ``query_vlm_point_local`` (``LFM3-VL-2B``).
    """
    if fara_fn is not None:
        return fara_fn, {
            "selected": "fara_fn",
            "fara_available": True,
            "model": "fara1.5-4b",
            "reason": None,
            "fallback_used": False,
        }
    probe = probe_fara_availability(
        endpoint=endpoint,
        model_dir=model_dir,
        check_llama_swap=check_llama_swap,
    )
    if probe["available"] and probe.get("model"):
        fara_model = str(probe["model"])
        fara_endpoint = str(probe["endpoint"] or endpoint)
        return (
            lambda img, q: query_fara_point_local(img, q, endpoint=fara_endpoint, model=fara_model),
            {
                "selected": "fara1.5-4b",
                "fara_available": True,
                "model": fara_model,
                "endpoint": fara_endpoint,
                "reason": None,
                "fallback_used": False,
            },
        )
    fallback_fn = vlm_fn or (lambda img, q: query_vlm_point_local(img, q, endpoint=endpoint))
    return fallback_fn, {
        "selected": DEFAULT_FALLBACK_VLM,
        "fara_available": False,
        "model": DEFAULT_FALLBACK_VLM,
        "endpoint": endpoint,
        "reason": probe["reason"],
        "fallback_used": True,
    }


def propose_regions_with_omniparser(
    frame_bgr: np.ndarray,
    *,
    query: str | None = None,
    omniparser_fn: Optional[Callable[..., dict[str, Any]]] = None,
    uia_controls: Sequence[UIAControl] = (),
    screen_bounds: Optional[tuple[int, int, int, int]] = None,
    confidence: float = 0.1,
    iou: float = 0.7,
) -> dict[str, Any]:
    """Run OmniParser box proposals and optionally fuse them with UIA controls.

    Uses ``omniparser_fn`` if injected; otherwise lazily instantiates
    ``OmniParserPlugin`` without downloading weights. Returns an honest
    unavailable dict if weights or dependencies are missing.
    """
    h, w = int(frame_bgr.shape[0]), int(frame_bgr.shape[1])
    if w <= 0 or h <= 0:
        return {
            "available": False,
            "active_detector": None,
            "elements": [],
            "candidates_norm": [],
            "fusion": None,
            "error": "empty frame",
        }
    try:
        image_b64 = _encode_frame_jpeg_b64(frame_bgr, quality=85)
    except Exception as exc:  # noqa: BLE001
        return {
            "available": False,
            "active_detector": None,
            "elements": [],
            "candidates_norm": [],
            "fusion": None,
            "error": f"frame encode failed: {exc}",
        }

    if omniparser_fn is not None:
        try:
            raw = omniparser_fn(image_b64, query=query, confidence=confidence, iou=iou)
        except Exception as exc:  # noqa: BLE001
            return {
                "available": False,
                "active_detector": None,
                "elements": [],
                "candidates_norm": [],
                "fusion": None,
                "error": f"omniparser proposal failed: {exc}",
            }
    else:
        try:
            from jarvis_one.plugins.vision_omniparser.plugin import OmniParserPlugin  # noqa: PLC0415

            plugin = OmniParserPlugin()
            coro = plugin.ground(
                image_b64,
                query=query,
                confidence=confidence,
                iou=iou,
                use_captioner=False,
            )
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                raw = asyncio.run(coro)
            else:
                # Never hijack an already-running event loop.
                coro.close()
                return {
                    "available": False,
                    "active_detector": None,
                    "elements": [],
                    "candidates_norm": [],
                    "fusion": None,
                    "error": "cannot run default async OmniParserPlugin inside an active event loop; pass omniparser_fn",
                }
        except Exception as exc:  # noqa: BLE001
            return {
                "available": False,
                "active_detector": None,
                "elements": [],
                "candidates_norm": [],
                "fusion": None,
                "error": f"omniparser unavailable: {exc}",
            }

    if not isinstance(raw, dict) or not raw.get("available"):
        return {
            "available": False,
            "active_detector": raw.get("active_detector") if isinstance(raw, dict) else None,
            "elements": [],
            "candidates_norm": [],
            "fusion": None,
            "error": (raw.get("error") if isinstance(raw, dict) else None) or "omniparser unavailable",
        }

    img_w = float(raw.get("image_width") or w)
    img_h = float(raw.get("image_height") or h)
    boxes: list[BoxElement] = []
    for item in raw.get("elements") or ():
        xyxy = item.get("bbox_xyxy") if isinstance(item, dict) else None
        if not isinstance(xyxy, (list, tuple)) or len(xyxy) != 4:
            continue
        x1, y1, x2, y2 = (float(v) for v in xyxy)
        nx1 = max(0.0, min(1.0, x1 / max(1.0, img_w)))
        ny1 = max(0.0, min(1.0, y1 / max(1.0, img_h)))
        nx2 = max(nx1, min(1.0, x2 / max(1.0, img_w)))
        ny2 = max(ny1, min(1.0, y2 / max(1.0, img_h)))
        if nx2 <= nx1 or ny2 <= ny1:
            continue
        boxes.append(
            BoxElement(
                source="omniparser",
                label=str(item.get("caption") or item.get("class_name") or "icon"),
                bbox_norm=(nx1, ny1, nx2 - nx1, ny2 - ny1),
                confidence=float(item.get("confidence", 0.0)),
                metadata={
                    "detector": raw.get("active_detector"),
                    "id": item.get("id"),
                },
            )
        )

    fusion: Optional[FusionResult] = None
    if uia_controls:
        bounds = screen_bounds or (0, 0, w, h)
        fusion = fuse_uia_and_vision(uia_controls, boxes, screen_bounds=bounds)
        candidates = [el.center_norm for el in fusion.elements if el.source == "omniparser"]
    else:
        candidates = [el.center_norm for el in boxes]

    return {
        "available": True,
        "active_detector": raw.get("active_detector"),
        "elements": boxes,
        "candidates_norm": candidates,
        "fusion": fusion,
        "error": None,
    }

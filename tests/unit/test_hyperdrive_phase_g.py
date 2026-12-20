"""Phase G tests: UFO^2 UIA/Vision dedup & training-free GroundCascade across 5 dense icons."""

from __future__ import annotations

import numpy as np

from jarvis_one.desktop.uia_delta import UIAControl
from jarvis_one.desktop.vision_grounder import (
    BoxElement,
    GroundCascade,
    fuse_uia_and_vision,
)


def test_ufo2_uia_vision_dedup_over_10_percent() -> None:
    uia = [
        UIAControl("Button:Save:", "Button", "Save", rect_px=(100, 100, 200, 150)),
        UIAControl("Button:Open:", "Button", "Open", rect_px=(220, 100, 320, 150)),
    ]
    # 5 visual detections: 3 overlap UIA >10%, 2 are genuinely unlabeled custom icons
    vision = [
        BoxElement("omniparser", "disk icon", (105 / 1920, 102 / 1080, 90 / 1920, 44 / 1080), 0.92),  # overlaps Save
        BoxElement("yolo26n", "button", (110 / 1920, 105 / 1080, 80 / 1920, 40 / 1080), 0.88),         # overlaps Save
        BoxElement("omniparser", "folder", (225 / 1920, 102 / 1080, 90 / 1920, 44 / 1080), 0.91),      # overlaps Open
        BoxElement("omniparser", "custom_gear", (500 / 1920, 400 / 1080, 40 / 1920, 40 / 1080), 0.85), # unique
        BoxElement("yolo26n", "canvas_node", (700 / 1920, 500 / 1080, 50 / 1920, 50 / 1080), 0.80),    # unique
    ]
    res = fuse_uia_and_vision(uia, vision, screen_bounds=(0, 0, 1920, 1080), overlap_threshold=0.10)
    assert res.uia_count == 2
    assert res.vision_deduped == 3
    assert res.vision_kept == 2
    assert abs(res.dedup_rate - 0.60) < 0.001
    assert len(res.elements) == 4


def test_ground_cascade_5_dense_icon_targets() -> None:
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    gc = GroundCascade(tau_s=0.04, detail_half_norm=0.18)

    # Targets 1-3: Stage-1 fast-path self-consistency (Context & Detail agree within tau_s)
    fast_hits = 0
    for cx, cy in [(0.25, 0.25), (0.50, 0.50), (0.75, 0.60)]:
        r = gc.ground(
            frame,
            "icon",
            context_fn=lambda _img, _q, p=(cx, cy): p,
            detail_fn=lambda _img, _q: (0.51, 0.49),  # center of crop == p_C + tiny shift
        )
        assert r.ok is True and r.uncertain is False
        assert r.stage == "stage1_fast_path"
        fast_hits += 1
    assert fast_hits == 3

    # Target 4: Zoom hid surrounding toolbar context (duplicate icon!) -> Detail drifts, OmniParser confirms Context p_C
    p_c = (0.30, 0.30)
    r_ctx = gc.ground(
        frame,
        "second save icon",
        context_fn=lambda _img, _q: p_c,
        detail_fn=lambda _img, _q: (0.92, 0.90),  # zoomed crop locks onto WRONG duplicate icon
        second_opinion_candidates=[(0.305, 0.295), (0.80, 0.80)],
    )
    assert r_ctx.ok is True
    assert r_ctx.stage == "stage2_context_preserved"
    assert r_ctx.point_norm == p_c

    # Target 5: Context, Detail, and second opinion ALL disagree -> refuse blind click, return uncertain highlight
    r_unc = gc.ground(
        frame,
        "ambiguous icon",
        context_fn=lambda _img, _q: (0.20, 0.20),
        detail_fn=lambda _img, _q: (0.95, 0.95),
        second_opinion_candidates=[(0.85, 0.10)],
    )
    assert r_unc.ok is False
    assert r_unc.uncertain is True
    assert r_unc.point_norm is None
    assert r_unc.stage == "stage2_uncertain"
    assert r_unc.highlight_region is not None

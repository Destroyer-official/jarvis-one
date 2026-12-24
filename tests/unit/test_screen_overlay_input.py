from __future__ import annotations

from typing import Any

import pytest

from jarvis_one.desktop.screen_overlay import (
    HTCLIENT,
    HTTRANSPARENT,
    WS_EX_LAYERED,
    WS_EX_TRANSPARENT,
    ScreenOverlay,
    _GdiObjectCache,
    _iter_unique_rects,
    _selected_object,
    _set_ex_transparent,
    _wants_ex_transparent,
)


def test_overlay_style_keeps_dismissible_teach_notes_interactive() -> None:
    overlay = ScreenOverlay()
    base_style = WS_EX_LAYERED | WS_EX_TRANSPARENT

    assert _wants_ex_transparent(overlay.mode, overlay._state.boxes)
    assert _set_ex_transparent(base_style, True) == base_style

    ann_id = overlay.show_note(0.5, 0.5, "Dismiss me")
    assert not _wants_ex_transparent(overlay.mode, overlay._state.boxes)
    interactive_style = _set_ex_transparent(base_style, False)
    assert interactive_style == WS_EX_LAYERED

    overlay.set_mode("execution")
    assert _wants_ex_transparent(overlay.mode, overlay._state.boxes)
    assert _set_ex_transparent(interactive_style, True) == base_style
    overlay.set_mode("teach")
    assert overlay.dismiss_annotation(ann_id)
    assert _wants_ex_transparent(overlay.mode, overlay._state.boxes)
    assert _set_ex_transparent(interactive_style, True) == base_style


def test_overlay_hit_test_accepts_only_the_dismiss_rectangle() -> None:
    overlay = ScreenOverlay()
    overlay.show_note(0.5, 0.5, "Dismiss me")
    overlay._state.boxes[0].dismiss_rect_px = (100, 200, 118, 218)

    assert overlay.hit_test_result(100, 200) == HTCLIENT
    assert overlay.hit_test_result(117, 217) == HTCLIENT
    assert overlay.hit_test_result(118, 217) == HTTRANSPARENT
    assert overlay.hit_test_result(117, 218) == HTTRANSPARENT
    assert overlay.hit_test_result(99, 200) == HTTRANSPARENT


def test_overlay_paint_blits_duplicate_dirty_rectangles_once() -> None:
    first = (0, 0, 120, 40)
    second = (500, 300, 640, 450)
    assert list(_iter_unique_rects([first, second, first])) == [first, second]


def test_gdi_resources_are_reused_pruned_and_disposed_after_deselect() -> None:
    class FakeGdi:
        def __init__(self) -> None:
            self.created: list[tuple[str, int]] = []
            self.deleted: list[int] = []
            self.selected: dict[int, int] = {}
            self._next_handle = 1

        def _create(self, kind: str) -> int:
            handle = self._next_handle
            self._next_handle += 1
            self.created.append((kind, handle))
            return handle

        def CreateSolidBrush(self, _color: int) -> int:
            return self._create("brush")

        def CreatePen(self, _style: int, _width: int, _color: int) -> int:
            return self._create("pen")

        def LOGFONT(self) -> Any:
            return type("FakeLogFont", (), {})()

        def CreateFontIndirect(self, logfont: Any) -> int:
            assert logfont.lfHeight == -16
            assert logfont.lfFaceName == "Segoe UI"
            assert logfont.lfWeight == 400
            return self._create("font")

        def SelectObject(self, dc: int, handle: int | None) -> int | None:
            previous = self.selected.get(dc)
            if handle is None:
                self.selected.pop(dc, None)
            else:
                self.selected[dc] = handle
            return previous

        def DeleteObject(self, handle: int) -> None:
            assert handle not in self.selected.values()
            self.deleted.append(handle)

    gui = FakeGdi()
    con = type(
        "FakeConstants",
        (),
        {
            "PS_SOLID": 0,
            "FW_NORMAL": 400,
            "DEFAULT_CHARSET": 1,
            "OUT_DEFAULT_PRECIS": 0,
            "CLIP_DEFAULT_PRECIS": 0,
            "DEFAULT_QUALITY": 0,
            "DEFAULT_PITCH": 0,
            "FF_DONTCARE": 0,
        },
    )
    cache = _GdiObjectCache()
    cache.begin_frame()
    brush = cache.brush(gui, 0x123456)
    pen = cache.pen(gui, con, 2, 0x654321)
    font = cache.font(gui, con)

    assert cache.brush(gui, 0x123456) == brush
    assert len(gui.created) == 3
    with pytest.raises(RuntimeError, match="paint failed"), _selected_object(gui, 7, pen):
        raise RuntimeError("paint failed")
    cache.end_frame(gui)
    assert gui.selected == {}

    cache.begin_frame()
    assert cache.brush(gui, 0x123456) == brush
    cache.end_frame(gui)
    assert set(gui.deleted) == {pen, font}
    assert brush not in gui.deleted

    cache.dispose(gui)
    assert gui.deleted.count(brush) == 1
    assert set(gui.deleted) == {brush, pen, font}

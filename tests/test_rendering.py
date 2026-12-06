from __future__ import annotations

import io
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PIL import Image

from scanflow.utils.textblock import TextBlock


@pytest.fixture(scope="module")
def qt_app():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def test_render_returns_rgb_png_page_without_text_blocks(qt_app) -> None:
    from scanflow.rendering import render_translation

    page = np.full((60, 80, 3), (12, 34, 56), dtype=np.uint8)

    result = render_translation(page, [], target_lang="en")

    assert result.png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    decoded = Image.open(io.BytesIO(result.png_bytes))
    assert decoded.mode == "RGB"
    assert decoded.size == (80, 60)
    np.testing.assert_array_equal(np.asarray(decoded), page)
    assert result.text_block_count == 0


def test_translated_text_block_is_painted_inside_its_fitted_area(qt_app) -> None:
    from scanflow.rendering.compositor import render_translation

    page = np.full((120, 200, 3), 255, dtype=np.uint8)
    block = _block()

    result = render_translation(page, [block], target_lang="en")
    painted = np.asarray(Image.open(io.BytesIO(result.png_bytes)))

    assert result.text_block_count == 1
    assert result.text_blocks[0].text == "hello"
    x1, y1, x2, y2 = result.text_blocks[0].xyxy
    assert 20 < x1 < x2 < 180 and 20 < y1 < y2 < 80
    changed = np.any(painted != page, axis=2)
    assert changed.any()
    ys, xs = np.where(changed)
    assert xs.min() >= x1 and xs.max() < x2
    assert ys.min() >= y1 and ys.max() < y2


def test_vertical_cjk_requires_internal_layout_hook(qt_app) -> None:
    from PySide6.QtGui import QFontDatabase

    from scanflow.rendering.compositor import (
        _force_zh_layout_for_tests,
        render_translation,
    )

    page = np.full((220, 160, 3), 255, dtype=np.uint8)
    block = _block(
        xyxy=(20, 20, 140, 200),
        translation="漢字垂直排版測試",
        direction="vertical",
        source_lang="zh",
    )

    with _force_zh_layout_for_tests():
        vertical = render_translation(page, [block], target_lang="en")
    horizontal = render_translation(page, [block], target_lang="en")

    assert vertical.text_blocks[0].vertical is True
    assert horizontal.text_blocks[0].vertical is False
    vertical_pixels = np.asarray(Image.open(io.BytesIO(vertical.png_bytes)))
    horizontal_pixels = np.asarray(Image.open(io.BytesIO(horizontal.png_bytes)))
    assert np.any(vertical_pixels != page)
    cjk_fonts = QFontDatabase.families(QFontDatabase.WritingSystem.SimplifiedChinese)
    cjk_fonts += QFontDatabase.families(QFontDatabase.WritingSystem.TraditionalChinese)
    if cjk_fonts:
        assert np.any(vertical_pixels != horizontal_pixels)

    with pytest.raises(ValueError):
        render_translation(page, [], target_lang="zh")
    with pytest.raises(ValueError):
        render_translation(page, [], target_lang="ja")


def test_rotated_text_block_is_composited(qt_app) -> None:
    from scanflow.rendering.compositor import render_translation

    page = np.full((200, 200, 3), 255, dtype=np.uint8)
    block = _block(xyxy=(60, 60, 140, 140), translation="ROT", angle=45)

    rotated = render_translation(page, [block], target_lang="en")
    straight = render_translation(
        page, [_block(xyxy=(60, 60, 140, 140), translation="ROT")], target_lang="en"
    )

    assert rotated.text_blocks[0].rotation == 45
    rotated_pixels = np.asarray(Image.open(io.BytesIO(rotated.png_bytes)))
    straight_pixels = np.asarray(Image.open(io.BytesIO(straight.png_bytes)))
    assert np.any(rotated_pixels != page)
    assert np.count_nonzero(rotated_pixels != straight_pixels) > 20


def test_arabic_target_uses_qt_bidi_layout(qt_app) -> None:
    from PySide6.QtCore import Qt

    from scanflow.rendering.compositor import render_translation

    page = np.full((100, 240, 3), 255, dtype=np.uint8)
    block = _block(xyxy=(20, 20, 220, 70), translation="abc مرحبا")

    arabic = render_translation(page, [block], target_lang="ar")
    english = render_translation(page, [block], target_lang="en")

    assert arabic.text_blocks[0].direction == Qt.LayoutDirection.RightToLeft
    assert english.text_blocks[0].direction == Qt.LayoutDirection.LeftToRight
    arabic_pixels = np.asarray(Image.open(io.BytesIO(arabic.png_bytes)))
    english_pixels = np.asarray(Image.open(io.BytesIO(english.png_bytes)))
    assert np.any(arabic_pixels != page)
    assert np.any(arabic_pixels != english_pixels)


def test_arabic_glyphs_are_shaped_by_qt(qt_app) -> None:
    from PySide6.QtGui import QFontDatabase

    from scanflow.rendering import render_translation

    if not QFontDatabase.families(QFontDatabase.WritingSystem.Arabic):
        pytest.skip("no font with Arabic coverage installed")

    page = np.full((90, 180, 3), 255, dtype=np.uint8)

    def paint(translation: str) -> np.ndarray:
        block = _block(xyxy=(10, 10, 170, 70), translation=translation)
        result = render_translation(
            page, [block], target_lang="ar", outline_color=None
        )
        return np.asarray(Image.open(io.BytesIO(result.png_bytes)))

    assert np.any(paint("لا") != paint("ل ا"))


def test_outline_is_painted_around_translated_text(qt_app) -> None:
    from scanflow.rendering.compositor import render_translation

    page = np.full((100, 180, 3), 255, dtype=np.uint8)
    block = _block(xyxy=(20, 20, 160, 70), translation="AB")

    without_outline = render_translation(
        page, [block], target_lang="en", outline_color=None
    )
    with_outline = render_translation(
        page,
        [block],
        target_lang="en",
        outline_color="#FF0000",
        outline_width=3,
    )

    plain = np.asarray(Image.open(io.BytesIO(without_outline.png_bytes)))
    outlined = np.asarray(Image.open(io.BytesIO(with_outline.png_bytes)))
    is_red = (outlined[:, :, 0] > 180) & (outlined[:, :, 1] < 80) & (outlined[:, :, 2] < 80)
    assert is_red.any()
    assert not ((plain[:, :, 0] > 180) & (plain[:, :, 1] < 80) & (plain[:, :, 2] < 80)).any()
    assert (outlined[:, :, :3].min(axis=2) < 100).any()


def test_vertical_bubble_fits_text_inside_bubble_interior(qt_app) -> None:
    from scanflow.rendering.compositor import (
        _force_zh_layout_for_tests,
        render_translation,
    )

    page = np.full((140, 220, 3), 255, dtype=np.uint8)
    bubble_bbox = np.array([20, 20, 180, 100])
    block = _block(
        xyxy=(20, 20, 180, 100),
        translation="漢字",
        text_class="text_bubble",
        bubble_bbox=bubble_bbox,
        direction="vertical",
        source_lang="zh",
    )

    with _force_zh_layout_for_tests():
        result = render_translation(page, [block], target_lang="en")

    x1, y1, x2, y2 = result.text_blocks[0].xyxy
    assert (x1, y1, x2, y2) == (44, 32, 156, 88)
    assert (x2 - x1) * (y2 - y1) < 0.5 * 160 * 80
    assert result.text_blocks[0].vertical is True


def test_long_translation_wraps_and_shrinks_to_fit(qt_app) -> None:
    from scanflow.rendering.compositor import render_translation

    page = np.full((160, 240, 3), 255, dtype=np.uint8)
    block = _block(
        xyxy=(30, 30, 130, 120),
        translation="This translated sentence is far too long for a single line",
    )

    result = render_translation(
        page, [block], target_lang="en", max_font_size=32, min_font_size=10
    )

    layout = result.text_blocks[0]
    assert "\n" in layout.text
    assert layout.font_size < 32
    painted = np.asarray(Image.open(io.BytesIO(result.png_bytes)))
    changed = np.any(painted != page, axis=2)
    assert changed.any()


def test_single_character_translations_are_rendered_but_blank_ones_are_skipped(
    qt_app,
) -> None:
    from scanflow.rendering.compositor import render_translation

    page = np.full((80, 260, 3), 255, dtype=np.uint8)
    blocks = [
        _block(xyxy=(10, 10, 60, 60), translation="?"),
        _block(xyxy=(70, 10, 120, 60), translation="好"),
        _block(xyxy=(130, 10, 180, 60), translation="Hello"),
        _block(xyxy=(190, 10, 240, 60), translation="   "),
    ]

    result = render_translation(page, blocks, target_lang="en")

    assert result.text_block_count == 3
    assert [layout.text for layout in result.text_blocks] == ["?", "好", "Hello"]


def test_render_translation_does_not_mutate_the_callers_text_blocks(qt_app) -> None:
    from scanflow.rendering.compositor import (
        _force_zh_layout_for_tests,
        render_translation,
    )

    page = np.full((140, 220, 3), 255, dtype=np.uint8)
    block = _block(
        xyxy=(20, 20, 180, 100),
        translation="漢字",
        text_class="text_bubble",
        bubble_bbox=np.array([20, 20, 180, 100]),
        direction="vertical",
        source_lang="zh",
    )
    original_xyxy = block.xyxy.copy()

    with _force_zh_layout_for_tests():
        result = render_translation(page, [block], target_lang="en")

    np.testing.assert_array_equal(block.xyxy, original_xyxy)
    assert result.text_block_count == 1


def test_text_block_partly_outside_the_page_is_clamped_before_rendering(qt_app) -> None:
    from scanflow.rendering.compositor import render_translation

    page = np.full((60, 80, 3), 255, dtype=np.uint8)
    block = _block(xyxy=(-20, -10, 100, 50), translation="Hello")

    result = render_translation(page, [block], target_lang="en")

    x1, y1, x2, y2 = result.text_blocks[0].xyxy
    assert 0 <= x1 < x2 <= 80
    assert 0 <= y1 < y2 <= 60
    assert result.text_block_count == 1


def test_per_block_styling_is_not_part_of_the_service_surface(qt_app) -> None:
    from scanflow.rendering.compositor import render_translation

    page = np.full((80, 180, 3), 255, dtype=np.uint8)
    styled = _block(
        xyxy=(10, 10, 170, 70),
        translation="AB",
        font_color=(255, 0, 0),
        alignment="right",
    )
    styled.bold = True
    styled.italic = True
    styled.underline = True
    plain = _block(xyxy=(10, 10, 170, 70), translation="AB")

    styled_result = render_translation(
        page, [styled], target_lang="en", outline_color=None
    )
    plain_result = render_translation(
        page, [plain], target_lang="en", outline_color=None
    )
    painted = np.asarray(Image.open(io.BytesIO(styled_result.png_bytes)))
    expected = np.asarray(Image.open(io.BytesIO(plain_result.png_bytes)))
    is_red = (painted[:, :, 0] > 180) & (painted[:, :, 1] < 80) & (painted[:, :, 2] < 80)

    assert styled_result.text_block_count == 1
    np.testing.assert_array_equal(painted, expected)
    assert not is_red.any()


def test_renderer_resources_are_closed_after_rendering(qt_app, monkeypatch) -> None:
    from scanflow.rendering import compositor, save_renderer

    created: list[TrackingRenderer] = []

    class TrackingRenderer(save_renderer.ImageSaveRenderer):
        def __init__(self, page):
            super().__init__(page)
            self.was_closed = False
            created.append(self)

        def close(self) -> None:
            self.was_closed = True
            super().close()

    monkeypatch.setattr(compositor, "ImageSaveRenderer", TrackingRenderer)

    page = np.full((60, 100, 3), 255, dtype=np.uint8)
    result = compositor.render_translation(
        page, [_block(xyxy=(10, 10, 90, 50))], target_lang="en"
    )

    assert result.text_block_count == 1
    assert len(created) == 1
    assert created[0].was_closed is True


def test_render_translation_works_across_worker_threads_with_main_qt_app(qt_app) -> None:
    import threading

    from scanflow.rendering.compositor import render_translation

    page = np.full((120, 220, 3), 255, dtype=np.uint8)
    block = _block(xyxy=(20, 20, 200, 90), translation="مرحبا بالعالم")
    results = []
    errors = []

    def run_in_worker() -> None:
        try:
            rendered = render_translation(page, [block], target_lang="ar")
            arr = np.asarray(Image.open(io.BytesIO(rendered.png_bytes)))
            results.append((rendered.text_block_count, int(arr.min()), int(arr.max()), float(arr.mean())))
        except BaseException as exc:  # pragma: no cover - diagnostic capture
            errors.append(exc)

    for _ in range(3):
        thread = threading.Thread(target=run_in_worker)
        thread.start()
        thread.join(timeout=15)
        assert not thread.is_alive()

    assert not errors
    assert len(results) == 3
    for count, px_min, px_max, px_mean in results:
        assert count == 1
        assert px_min < 120
        assert px_max == 255
        assert px_mean > 200.0


def test_auto_text_color_uses_light_text_and_dark_outline_on_dark_bubbles(qt_app) -> None:
    from scanflow.rendering.compositor import render_translation

    # Dark bubble background (20, 20, 25) with detected white text color (255, 255, 255).
    page = np.full((120, 200, 3), 20, dtype=np.uint8)
    block = _block(
        xyxy=(20, 20, 180, 100),
        translation="HELLO",
        font_color=(255, 255, 255),
    )

    result = render_translation(page, [block], target_lang="en", auto_text_color=True)
    painted = np.asarray(Image.open(io.BytesIO(result.png_bytes)))

    # Bright text pixels must appear near the vertical center (not stuck at the top edge).
    bright = painted.mean(axis=2) > 200
    assert bright.any()
    ys, _xs = np.where(bright)
    assert 35 <= float(ys.mean()) <= 85


def _block(
    xyxy=(20, 20, 180, 80),
    translation="hello",
    **kwargs,
) -> TextBlock:
    defaults = dict(
        text_bbox=np.array(xyxy),
        translation=translation,
        text="original",
        text_class="text_free",
    )
    defaults.update(kwargs)
    return TextBlock(**defaults)

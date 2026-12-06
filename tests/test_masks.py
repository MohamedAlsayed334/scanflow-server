"""Text-removal mask tests with no LaMa model or ONNX session."""

from __future__ import annotations

import numpy as np

from scanflow.inpainting.boxes import merge_overlapping_padded_boxes
from scanflow.utils.image_utils import (
    build_block_mask_data,
    clip_mask_components_to_bubble,
    clip_mask_to_bubble,
    generate_mask,
)
from scanflow.utils.textblock import TextBlock


def make_block(xyxy: tuple[int, int, int, int] = (10, 10, 40, 30), **kwargs: object) -> TextBlock:
    values: dict[str, object] = dict(
        text_bbox=np.array(xyxy, dtype=np.int32),
        text="original",
        translation="translated",
    )
    values.update(kwargs)
    return TextBlock(**values)


def make_page() -> np.ndarray:
    page = np.full((80, 120, 3), 255, dtype=np.uint8)
    page[14:20, 14:20] = 0
    page[14:20, 24:30] = 0
    page[50:56, 90:96] = 0
    return page


def test_generate_mask_covers_glyphs_of_renderable_text_blocks() -> None:
    page = make_page()

    mask = generate_mask(page, [make_block()], default_padding=3)

    assert mask.shape == page.shape[:2]
    assert mask[16, 16] > 0
    assert mask[16, 26] > 0
    assert mask[60, 60] == 0


def test_generate_mask_ignores_blocks_without_source_or_translated_text() -> None:
    page = make_page()
    blocks = [
        make_block((10, 10, 40, 30), text="", translation=""),
        make_block((80, 48, 110, 66), text="", translation=""),
    ]

    mask = generate_mask(page, blocks, default_padding=3)

    assert not np.any(mask)


def test_build_block_mask_data_returns_crop_mask_and_page_bounds() -> None:
    crop_mask, bounds = build_block_mask_data(make_page(), make_block(), default_padding=3)

    assert crop_mask is not None
    assert bounds == (9, 9, 41, 31)
    assert crop_mask.shape == (22, 32)
    assert crop_mask[5, 5] > 0


def test_bubble_clipping_drops_mask_pixels_outside_the_bubble() -> None:
    mask = np.zeros((80, 80), dtype=np.uint8)
    mask[40, 40] = 255
    mask[2, 2] = 255

    clipped = clip_mask_to_bubble(mask, (0, 0, 80, 80), (10, 10, 70, 70), inset=2)

    assert clipped[40, 40] == 255
    assert clipped[2, 2] == 0


def test_component_clipping_keeps_whole_components_inside_the_bubble() -> None:
    mask = np.zeros((80, 80), dtype=np.uint8)
    mask[38:44, 38:44] = 255  # connected component inside the Bubble
    mask[2:6, 2:6] = 255  # connected component outside the Bubble

    clipped = clip_mask_components_to_bubble(mask, (0, 0, 80, 80), (10, 10, 70, 70), inset=2)

    assert clipped[40, 40] > 0
    assert not np.any(clipped[2:6, 2:6])


def test_padded_inpainting_boxes_merge_and_clamp_to_the_page() -> None:
    merged = merge_overlapping_padded_boxes(
        [(20, 20, 20, 20), (30, 30, 20, 20), (0, 90, 20, 20)],
        (100, 200, 3),
        pad=5,
    )

    assert merged == [(15, 15, 55, 55), (0, 85, 25, 100)]


def test_detect_content_mask_keeps_glyph_touching_one_crop_border() -> None:
    from scanflow.detection.utils.content import detect_content_mask_in_bbox

    crop = np.full((32, 48, 3), 255, dtype=np.uint8)
    # Glyph touching the left crop edge (x=0), should NOT be discarded.
    crop[8:22, 0:8] = 0
    # Full-width top border frame line, should be ignored.
    crop[0:2, 0:48] = 0

    mask = detect_content_mask_in_bbox(crop)

    assert mask[14, 4] > 0
    assert mask[0, 24] == 0


def test_tight_misclassified_bubble_does_not_clip_text_mask() -> None:
    page = np.full((120, 240, 3), 255, dtype=np.uint8)
    # Text spans x=20..200, while misclassified bubble_xyxy is smaller than text_bbox.
    page[40:70, 22:36] = 0
    page[40:70, 180:196] = 0
    block = make_block(
        (20, 35, 200, 75),
        text_class="text_bubble",
        bubble_bbox=np.array([25, 38, 190, 72], dtype=np.int32),
    )

    mask = generate_mask(page, [block], default_padding=5)

    assert mask[55, 28] > 0
    assert mask[55, 188] > 0

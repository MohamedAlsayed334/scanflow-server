"""TextBlock geometry, reading order and independent-copy tests."""

from __future__ import annotations

import numpy as np

from scanflow.utils.textblock import (
    TextBlock,
    adjust_text_line_coordinates,
    lists_to_blk_list,
    sort_blk_list,
    sort_textblock_rectangles,
)


def block(xyxy: tuple[int, int, int, int], **kwargs: object) -> TextBlock:
    return TextBlock(text_bbox=np.array(xyxy, dtype=np.int32), **kwargs)


def label(block: TextBlock) -> str:
    return block.text


def test_textblock_reports_geometry_in_page_coordinates() -> None:
    subject = block((10, 20, 50, 80))

    np.testing.assert_array_equal(subject.xywh, [10, 20, 40, 60])
    np.testing.assert_array_equal(subject.center, [30, 50])


def test_textblock_texts_are_joined_with_spaces() -> None:
    subject = TextBlock(texts=["Hello", "world"], text="ignored")

    assert subject.text == "Hello world"


def test_deep_copy_does_not_share_mutable_state_with_the_original() -> None:
    subject = block(
        (10, 20, 50, 80),
        bubble_bbox=np.array([0, 0, 60, 90], dtype=np.int32),
        text_segm_points=np.array([[10, 20], [50, 80]], dtype=np.int32),
        lines=[[[10, 20], [50, 20]]],
        texts=["Hello", "world"],
        skipped_small_texts=[{"text": "x"}],
    )

    copied = subject.deep_copy()
    copied.xyxy[:] = [1, 2, 3, 4]
    copied.bubble_xyxy[:] = [0, 0, 1, 1]
    copied.segm_pts[0] = [99, 99]
    copied.lines[0][0][0] = [99, 99]
    copied.texts.append("extra")
    copied.skipped_small_texts.append({"text": "y"})

    np.testing.assert_array_equal(subject.xyxy, [10, 20, 50, 80])
    np.testing.assert_array_equal(subject.bubble_xyxy, [0, 0, 60, 90])
    np.testing.assert_array_equal(subject.segm_pts[0], [10, 20])
    assert subject.lines == [[[10, 20], [50, 20]]]
    assert subject.texts == ["Hello", "world"]
    assert subject.skipped_small_texts == [{"text": "x"}]


def test_sort_blk_list_orders_top_to_bottom_then_left_to_right() -> None:
    top = block((50, 0, 100, 20), text="top")
    top_left = block((0, 0, 40, 20), text="top left")
    bottom = block((0, 40, 100, 60), text="bottom")

    assert [label(b) for b in sort_blk_list([top, bottom, top_left])] == [
        "top left",
        "top",
        "bottom",
    ]


def test_sort_blk_list_honours_vertical_right_to_left_reading_order() -> None:
    left = block((0, 0, 40, 100), text="left", direction="vertical")
    left_lower = block((0, 40, 40, 140), text="left lower", direction="vertical")
    right = block((60, 0, 100, 100), text="right", direction="vertical")

    ordered = sort_blk_list([left, left_lower, right], right_to_left=True)

    assert [label(b) for b in ordered] == ["right", "left", "left lower"]


def test_sort_textblock_rectangles_groups_horizontal_lines_left_to_right() -> None:
    boxes = [
        ((40, 0, 60, 20), "right"),
        ((0, 40, 20, 60), "below"),
        ((0, 0, 20, 20), "left"),
    ]

    assert sort_textblock_rectangles(boxes, direction="hor_ltr") == [
        ((0, 0, 20, 20), "left"),
        ((40, 0, 60, 20), "right"),
        ((0, 40, 20, 60), "below"),
    ]


def test_sort_textblock_rectangles_groups_vertical_columns_right_to_left() -> None:
    boxes = [
        ((0, 0, 20, 20), "left top"),
        ((0, 40, 20, 60), "left bottom"),
        ((50, 0, 70, 20), "right top"),
    ]

    assert sort_textblock_rectangles(boxes, direction="ver_rtl") == [
        ((50, 0, 70, 20), "right top"),
        ((0, 0, 20, 20), "left top"),
        ((0, 40, 20, 60), "left bottom"),
    ]


def test_lists_to_blk_list_joins_no_space_scripts_without_spaces() -> None:
    japanese = block((0, 0, 100, 60), source_lang="ja")
    english = block((0, 0, 100, 60), source_lang="en")
    boxes = [(0, 0, 40, 20), (0, 30, 40, 50)]
    texts = ["漢字", "仮名"]

    result = lists_to_blk_list([japanese, english], boxes, texts)

    assert result[0].text == "漢字仮名"
    assert result[1].text == "漢字 仮名"


def test_adjust_text_line_coordinates_expands_then_clamps_to_the_page() -> None:
    page = np.zeros((50, 100, 3), dtype=np.uint8)

    assert adjust_text_line_coordinates((20, 10, 80, 40), 10, 10, page) == (
        17,
        9,
        83,
        41,
    )
    assert adjust_text_line_coordinates((0, 0, 100, 50), 10, 10, page) == (
        0,
        0,
        100,
        50,
    )

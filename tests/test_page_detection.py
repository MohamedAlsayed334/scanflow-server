from __future__ import annotations

from io import BytesIO

import numpy as np
import pytest
from PIL import Image, ImageDraw

from scanflow.detection.page_detection import (
    InvalidPageError,
    prepare_page,
)
from scanflow.detection.processor import TextBlockDetector
from scanflow.detection.rtdetr_v2_onnx import RTDetrV2ONNXDetection
from scanflow.detection.script_detection import ScriptDetector
from scanflow.utils.language_utils import source_lang_for_script


def encode_page(
    width: int,
    height: int,
    *,
    format: str = "PNG",
    ink_boxes: tuple[tuple[int, int, int, int], ...] = (),
) -> bytes:
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    for box in ink_boxes:
        draw.rectangle(box, fill="black")
    buffer = BytesIO()
    image.save(buffer, format=format)
    return buffer.getvalue()


class EmptyDetrSession:
    """Stub ONNX session that detects no Text blocks."""

    def __init__(self) -> None:
        self.feeds: list[dict] = []

    def run(self, output_names, feed):
        self.feeds.append(feed)
        return [
            np.zeros((1, 0), dtype=np.int64),
            np.zeros((1, 0, 4), dtype=np.float32),
            np.zeros((1, 0), dtype=np.float32),
        ]


def test_prepare_page_caps_long_side_at_1600_px() -> None:
    result = prepare_page(
        encode_page(3200, 1600),
        detector_session=EmptyDetrSession(),
    )

    assert result.image.shape == (800, 1600, 3)


def test_prepare_page_leaves_small_pages_unchanged() -> None:
    result = prepare_page(
        encode_page(900, 1200),
        detector_session=EmptyDetrSession(),
    )

    assert result.image.shape == (1200, 900, 3)


@pytest.mark.parametrize("payload", [b"", b"not an image"])
def test_prepare_page_rejects_invalid_page(payload: bytes) -> None:
    with pytest.raises(InvalidPageError):
        prepare_page(payload, detector_session=EmptyDetrSession())


def test_prepare_page_rejects_oversized_page() -> None:
    with pytest.raises(InvalidPageError):
        prepare_page(
            encode_page(64, 64),
            max_upload_bytes=16,
            detector_session=EmptyDetrSession(),
        )


def test_prepare_page_rejects_unsupported_format() -> None:
    image = Image.new("RGB", (64, 64), "white")
    buffer = BytesIO()
    image.save(buffer, format="BMP")

    with pytest.raises(InvalidPageError):
        prepare_page(buffer.getvalue(), detector_session=EmptyDetrSession())


class RecordingDetrSession:
    """Stub ONNX session returning one Bubble, two Text blocks and a low-score box."""

    def __init__(self) -> None:
        self.feeds: list[dict] = []

    def run(self, output_names, feed):
        self.feeds.append(feed)
        return [
            np.array([[0, 1, 2, 1]], dtype=np.int64),
            np.array(
                [
                    [
                        [40, 40, 240, 200],
                        [60, 80, 220, 140],
                        [320, 80, 520, 140],
                        [330, 200, 500, 260],
                    ]
                ],
                dtype=np.float32,
            ),
            np.array([[0.95, 0.9, 0.88, 0.2]], dtype=np.float32),
        ]


def test_prepare_page_builds_text_blocks_with_bubble_and_free_classes() -> None:
    session = RecordingDetrSession()
    detector = TextBlockDetector(engine=RTDetrV2ONNXDetection(session=session))

    result = prepare_page(
        encode_page(
            640,
            480,
            ink_boxes=((60, 80, 220, 140), (320, 80, 520, 140)),
        ),
        detector=detector,
        script_detector=ScriptDetector(
            session=StubOsdSession(label_index=3), labels=OSD_LABELS
        ),
    )

    assert len(result.text_blocks) == 2
    bubble_block, free_block = result.text_blocks
    assert list(bubble_block.xyxy) == [60, 80, 220, 140]
    assert list(bubble_block.bubble_xyxy) == [40, 40, 240, 200]
    assert bubble_block.text_class == "text_bubble"
    assert bubble_block.lines
    assert bubble_block.angle == 0
    assert list(free_block.xyxy) == [320, 80, 520, 140]
    assert free_block.bubble_xyxy is None
    assert free_block.text_class == "text_free"


def test_rtdetr_runs_at_640px_with_0_3_confidence() -> None:
    session = RecordingDetrSession()
    detector = TextBlockDetector(engine=RTDetrV2ONNXDetection(session=session))

    prepare_page(
        encode_page(640, 480),
        detector=detector,
        script_detector=ScriptDetector(
            session=StubOsdSession(label_index=3), labels=OSD_LABELS
        ),
    )

    feed = session.feeds[0]
    assert feed["images"].shape == (1, 3, 640, 640)
    assert feed["images"].dtype == np.float32
    assert feed["orig_target_sizes"].tolist() == [[640, 480]]
    assert detector.engine.confidence_threshold == 0.3


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        ("Latin", "en"),
        ("Han", "zh"),
        ("HanS", "zh"),
        ("HanT", "zh"),
        ("Japanese", "ja"),
        ("Japanese_vert", "ja"),
        ("Cyrillic", ""),
    ],
)
def test_source_lang_for_script_maps_supported_scripts(script: str, expected: str) -> None:
    assert source_lang_for_script(script) == expected


class StubOsdSession:
    """Stub OSD LSTM session that always predicts one Script label."""

    def __init__(self, label_index: int, label_count: int = 6) -> None:
        self.label_index = label_index
        self.label_count = label_count
        self.calls = 0

    def run(self, output_names, feed):
        self.calls += 1
        scores = np.zeros((8, self.label_count), dtype=np.float32)
        scores[:, self.label_index] = 1.0
        return [scores]


class ForbiddenOsdSession:
    """Stub that fails the test if OSD script detection runs."""

    def run(self, output_names, feed):
        raise AssertionError("OSD script detection must not run")


OSD_LABELS = ["NULL", "Broken", "Blank", "Latin", "Han", "Japanese_vert"]


@pytest.mark.parametrize(
    ("label_index", "expected"),
    [(3, "en"), (4, "zh"), (5, "ja")],
)
def test_prepare_page_detects_source_lang_from_scripts(
    label_index: int, expected: str
) -> None:
    session = StubOsdSession(label_index)
    script_detector = ScriptDetector(session=session, labels=OSD_LABELS)
    detector = TextBlockDetector(engine=RTDetrV2ONNXDetection(session=RecordingDetrSession()))

    result = prepare_page(
        encode_page(
            640,
            480,
            ink_boxes=((60, 80, 220, 140), (320, 80, 520, 140)),
        ),
        detector=detector,
        script_detector=script_detector,
    )

    assert result.source_lang == expected
    assert result.detected_source_lang == expected
    assert {block.script for block in result.text_blocks} == {OSD_LABELS[label_index]}
    assert {block.source_lang for block in result.text_blocks} == {expected}
    assert session.calls > 0


def test_prepare_page_uses_explicit_source_lang_without_script_detection() -> None:
    script_detector = ScriptDetector(
        session=ForbiddenOsdSession(), labels=OSD_LABELS
    )
    detector = TextBlockDetector(engine=RTDetrV2ONNXDetection(session=RecordingDetrSession()))

    result = prepare_page(
        encode_page(640, 480),
        source_lang="ja",
        detector=detector,
        script_detector=script_detector,
    )

    assert result.source_lang == "ja"
    assert {block.source_lang for block in result.text_blocks} == {"ja"}
    assert {block.script for block in result.text_blocks} == {""}


def test_prepare_page_without_text_returns_a_clean_result() -> None:
    script_detector = ScriptDetector(
        session=ForbiddenOsdSession(), labels=OSD_LABELS
    )
    detector = TextBlockDetector(engine=RTDetrV2ONNXDetection(session=EmptyDetrSession()))

    result = prepare_page(
        encode_page(640, 480),
        detector=detector,
        script_detector=script_detector,
    )

    assert result.text_blocks == []
    assert result.source_lang == ""
    assert result.image.shape == (480, 640, 3)

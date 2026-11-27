"""OCR routing cases not covered by the per-engine factory tests."""

from __future__ import annotations

import numpy as np

from scanflow.ocr.processor import OCRProcessor
from scanflow.utils.textblock import TextBlock

PAGE = np.zeros((200, 200, 3), dtype=np.uint8)


def make_block(
    xyxy: tuple[int, int, int, int], script: str = "", source_lang: str = ""
) -> TextBlock:
    return TextBlock(
        text_bbox=np.array(xyxy, dtype=np.int32),
        script=script,
        source_lang=source_lang,
    )


class RecordingEngine:
    def __init__(self, bucket: str) -> None:
        self.bucket = bucket

    def process_image(self, img: np.ndarray, blocks: list[TextBlock]) -> list[TextBlock]:
        for block in blocks:
            block.text = f"{self.bucket}:recognized"
        return blocks


class StubFactory:
    def __init__(self) -> None:
        self.requests: list[str] = []
        self.engines: dict[str, RecordingEngine] = {}

    def __call__(self, bucket: str, ocr_model: str) -> RecordingEngine:
        self.requests.append(bucket)
        return self.engines.setdefault(bucket, RecordingEngine(bucket))


def test_area_dominant_script_routes_auto_page_blocks_without_their_own_script() -> None:
    factory = StubFactory()
    unlabeled = make_block((0, 0, 90, 90))
    unlabeled_second = make_block((100, 0, 190, 90))
    latin = make_block((0, 110, 20, 130), script="Latin")

    OCRProcessor(source_lang="Auto", engine_factory=factory).process(
        PAGE, [unlabeled, unlabeled_second, latin]
    )

    assert factory.requests == ["en"]
    assert [block.text for block in (unlabeled, unlabeled_second, latin)] == [
        "en:recognized",
        "en:recognized",
        "en:recognized",
    ]


def test_mixed_scripts_do_not_dominate_and_fall_back_to_chinese_ocr() -> None:
    factory = StubFactory()
    unlabeled = make_block((0, 0, 40, 40))
    latin = make_block((50, 0, 90, 40), script="Latin")
    han = make_block((100, 0, 140, 40), script="HanS")

    OCRProcessor(source_lang="Auto", engine_factory=factory).process(
        PAGE, [unlabeled, latin, han]
    )

    assert [block.text for block in (unlabeled, latin, han)] == [
        "chinese:recognized",
        "en:recognized",
        "chinese:recognized",
    ]


def test_block_script_overrides_the_explicit_page_source_language() -> None:
    factory = StubFactory()
    japanese = make_block((10, 10, 50, 50), script="Japanese_vert")
    english = make_block((60, 10, 100, 50))

    OCRProcessor(source_lang="en", engine_factory=factory).process(
        PAGE, [japanese, english]
    )

    assert factory.requests == ["japanese", "en"]
    assert japanese.text == "japanese:recognized"
    assert english.text == "en:recognized"


def test_unsupported_script_uses_the_explicit_page_source_language() -> None:
    factory = StubFactory()
    block = make_block((10, 10, 50, 50), script="Cyrillic")

    OCRProcessor(source_lang="ja", engine_factory=factory).process(PAGE, [block])

    assert factory.requests == ["japanese"]
    assert block.text == "japanese:recognized"


def test_ocr_routing_records_the_source_language_on_every_text_block() -> None:
    factory = StubFactory()
    latin = make_block((10, 10, 50, 50), script="Latin")
    han = make_block((60, 10, 100, 50), script="HanT")
    japanese = make_block((110, 10, 150, 50), script="Japanese")

    OCRProcessor(source_lang=None, engine_factory=factory).process(
        PAGE, [latin, han, japanese]
    )

    assert [block.source_lang for block in (latin, han, japanese)] == [
        "en",
        "zh",
        "ja",
    ]

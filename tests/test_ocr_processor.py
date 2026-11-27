"""OCR stage tests using stubbed engines; no model weights are loaded."""

from __future__ import annotations

import numpy as np
import pytest

from scanflow.ocr.manga_ocr.mobile.onnx_engine import MangaOCRMobileONNXEngine
from scanflow.ocr.processor import OCRProcessor
from scanflow.utils.textblock import TextBlock

PAGE = np.zeros((100, 100, 3), dtype=np.uint8)


def make_block(
    script: str = "",
    *,
    box: tuple[int, int, int, int] = (10, 10, 40, 40),
    text_class: str = "text_bubble",
    source_lang: str = "",
    text: str = "",
) -> TextBlock:
    return TextBlock(
        text_bbox=np.array(box, dtype=np.int32),
        text_class=text_class,
        script=script,
        source_lang=source_lang,
        text=text,
    )


class RecordingEngine:
    """Stub OCR engine that records which Text blocks it recognized."""

    def __init__(self, bucket: str) -> None:
        self.bucket = bucket
        self.calls: list[list[TextBlock]] = []

    def process_image(self, img: np.ndarray, blocks: list[TextBlock]) -> list[TextBlock]:
        self.calls.append(list(blocks))
        for index, block in enumerate(blocks, start=1):
            block.text = f"{self.bucket}:{index}"
        return blocks


class StubEngineFactory:
    """Stand-in for the ONNX-backed OCR factory."""

    def __init__(self) -> None:
        self.requests: list[str] = []
        self.engines: dict[str, RecordingEngine] = {}

    def __call__(self, bucket: str, ocr_model: str = "Default") -> RecordingEngine:
        self.requests.append(bucket)
        return self.engines.setdefault(bucket, RecordingEngine(bucket))


@pytest.mark.parametrize(
    ("script", "bucket"),
    [
        ("Latin", "en"),
        ("Han", "chinese"),
        ("HanS", "chinese"),
        ("HanT", "chinese"),
        ("Japanese", "japanese"),
        ("Japanese_vert", "japanese"),
    ],
)
def test_ocr_processor_routes_text_block_by_script(script: str, bucket: str) -> None:
    factory = StubEngineFactory()
    block = make_block(script)

    result = OCRProcessor(engine_factory=factory).process(PAGE, [block])

    assert result == [block]
    assert factory.requests == [bucket]
    assert block.text == f"{bucket}:1"


def test_ocr_processor_treats_missing_page_source_lang_as_auto() -> None:
    factory = StubEngineFactory()
    block = make_block()

    OCRProcessor(source_lang=None, engine_factory=factory).process(PAGE, [block])

    assert factory.requests == ["chinese"]


def test_ocr_processor_routes_each_block_by_its_own_script() -> None:
    factory = StubEngineFactory()
    latin, han, japanese = (
        make_block("Latin"),
        make_block("HanS"),
        make_block("Japanese"),
    )

    OCRProcessor(engine_factory=factory).process(PAGE, [latin, han, japanese])

    assert factory.requests == ["en", "chinese", "japanese"]
    assert [latin.text, han.text, japanese.text] == [
        "en:1",
        "chinese:1",
        "japanese:1",
    ]


@pytest.mark.parametrize(
    ("source_lang", "bucket"),
    [
        ("en", "en"),
        ("zh", "chinese"),
        ("ja", "japanese"),
        ("English", "en"),
        ("Chinese", "chinese"),
        ("Japanese", "japanese"),
    ],
)
def test_ocr_processor_uses_page_source_lang_when_script_is_missing(
    source_lang: str, bucket: str
) -> None:
    factory = StubEngineFactory()
    block = make_block(source_lang=source_lang)

    OCRProcessor(source_lang=source_lang, engine_factory=factory).process(
        PAGE, [block]
    )

    assert factory.requests == [bucket]
    assert block.text == f"{bucket}:1"


@pytest.mark.parametrize(
    "box",
    [
        (10, 10, 40, 42),  # 32% of the Page height
        (10, 10, 61, 40),  # 51% of the Page width
    ],
)
def test_oversized_japanese_free_text_goes_to_ppocr_ja(
    box: tuple[int, int, int, int]
) -> None:
    factory = StubEngineFactory()
    block = make_block("Japanese", box=box, text_class="text_free")

    OCRProcessor(engine_factory=factory).process(PAGE, [block])

    assert factory.requests == ["japanese", "ja"]
    assert factory.engines["japanese"].calls == []
    assert factory.engines["ja"].calls == [[block]]
    assert block.text == "ja:1"


@pytest.mark.parametrize(
    "box",
    [
        (10, 10, 40, 40),  # exactly 30% of the Page height
        (10, 10, 60, 40),  # exactly 50% of the Page width
    ],
)
def test_japanese_free_text_at_override_threshold_stays_with_manga_ocr(
    box: tuple[int, int, int, int]
) -> None:
    factory = StubEngineFactory()
    block = make_block("Japanese", box=box, text_class="text_free")

    OCRProcessor(engine_factory=factory).process(PAGE, [block])

    assert factory.requests == ["japanese"]
    assert "ja" not in factory.engines
    assert factory.engines["japanese"].calls == [[block]]


def test_oversized_japanese_bubble_stays_with_manga_ocr() -> None:
    factory = StubEngineFactory()
    block = make_block("Japanese", box=(0, 0, 100, 100))

    OCRProcessor(engine_factory=factory).process(PAGE, [block])

    assert factory.requests == ["japanese"]
    assert "ja" not in factory.engines


def test_only_oversized_japanese_free_text_is_overridden() -> None:
    factory = StubEngineFactory()
    small_bubble = make_block("Japanese")
    large_free_text = make_block(
        "Japanese", box=(10, 10, 90, 50), text_class="text_free"
    )

    OCRProcessor(engine_factory=factory).process(PAGE, [small_bubble, large_free_text])

    assert factory.requests == ["japanese", "ja"]
    assert factory.engines["japanese"].calls == [[small_bubble]]
    assert factory.engines["ja"].calls == [[large_free_text]]


class FailingMangaModel:
    """Stub MangaOCR model that fails after crops have been prepared."""

    def process_batch(self, crops: list[np.ndarray]) -> list[str]:
        raise RuntimeError("MangaOCR model unavailable")


def test_manga_ocr_failure_leaves_text_block_empty() -> None:
    engine = MangaOCRMobileONNXEngine()
    engine.model = FailingMangaModel()
    factory = StubEngineFactory()
    factory.engines["japanese"] = engine
    block = make_block("Japanese", text="previous text")

    OCRProcessor(engine_factory=factory).process(PAGE, [block])

    assert block.text == ""
    assert factory.requests == ["japanese"]
    assert "ja" not in factory.engines


class UnavailableMangaFactory(StubEngineFactory):
    def __call__(self, bucket: str, ocr_model: str = "Default") -> RecordingEngine:
        self.requests.append(bucket)
        if bucket == "japanese":
            raise RuntimeError("MangaOCR model unavailable")
        return self.engines.setdefault(bucket, RecordingEngine(bucket))


def test_manga_ocr_initialization_failure_leaves_text_block_empty() -> None:
    factory = UnavailableMangaFactory()
    block = make_block("Japanese", text="previous text")

    OCRProcessor(engine_factory=factory).process(PAGE, [block])

    assert block.text == ""
    assert factory.requests == ["japanese"]


class EmptyRecognitionEngine:
    """Stub engine that recognizes nothing, with no fallback of its own."""

    def __init__(self) -> None:
        self.calls = 0

    def process_image(self, img: np.ndarray, blocks: list[TextBlock]) -> list[TextBlock]:
        self.calls += 1
        return blocks


def test_empty_recognition_does_not_trigger_cross_engine_retry() -> None:
    factory = StubEngineFactory()
    engine = EmptyRecognitionEngine()
    factory.engines["en"] = engine
    block = make_block("Latin")

    OCRProcessor(engine_factory=factory).process(PAGE, [block])

    assert factory.requests == ["en"]
    assert engine.calls == 1
    assert block.text == ""

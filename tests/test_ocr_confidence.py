"""PPOCR confidence tests: diagnostics only, never a routing decision."""

from __future__ import annotations

import logging

import numpy as np
import pytest

from scanflow.ocr.ppocr.engine import PPOCRv5Engine
from scanflow.ocr.processor import OCRProcessor
from scanflow.utils.textblock import TextBlock

PAGE = np.zeros((100, 100, 3), dtype=np.uint8)


class StubRecSession:
    """Minimal recognition session returning one low-confidence prediction."""

    def get_inputs(self) -> list[object]:
        return [type("Input", (), {"name": "x"})()]

    def get_outputs(self) -> list[object]:
        return [type("Output", (), {"name": "y"})()]

    def run(self, output_names, feed):
        return [np.zeros((1, 2, 3), dtype=np.float32)]


class StubDecoder:
    def __call__(self, logits, prob_threshold: float = 0.0):
        return ["recognized"], [0.12]


class CountingPPOCR(PPOCRv5Engine):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def process_image(self, img: np.ndarray, blocks: list[TextBlock]) -> list[TextBlock]:
        self.calls += 1
        return super().process_image(img, blocks)


class SingleEngineFactory:
    def __init__(self, engine: CountingPPOCR) -> None:
        self.engine = engine
        self.requests: list[str] = []

    def __call__(self, bucket: str, ocr_model: str) -> CountingPPOCR:
        self.requests.append(bucket)
        return self.engine


def test_ppocr_confidences_are_logged_without_retrying(
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = CountingPPOCR()
    engine.rec_sess = StubRecSession()
    engine.decoder = StubDecoder()
    factory = SingleEngineFactory(engine)
    block = TextBlock(
        text_bbox=np.array([10, 10, 40, 40], dtype=np.int32),
        text_class="text_bubble",
        source_lang="en",
        lines=[[[10, 10], [40, 10], [40, 40], [10, 40]]],
    )

    with caplog.at_level(logging.DEBUG, logger="scanflow.ocr.ppocr.engine"):
        OCRProcessor(engine_factory=factory).process(PAGE, [block])

    assert block.text == "recognized"
    assert "0.12" in caplog.text
    assert factory.requests == ["en"]
    assert engine.calls == 1

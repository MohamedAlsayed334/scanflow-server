"""OCR engine selection tests with ONNX initialization stubbed out."""

from __future__ import annotations

import pytest

from scanflow.ocr.factory import OCRFactory
from scanflow.ocr.manga_ocr.mobile.onnx_engine import MangaOCRMobileONNXEngine
from scanflow.ocr.ppocr.engine import LANG_TO_REC_MODEL, PPOCRv5Engine
from scanflow.utils.download import ModelID


@pytest.fixture(autouse=True)
def clear_engine_cache() -> object:
    OCRFactory._engines.clear()
    yield
    OCRFactory._engines.clear()


def _stub_ppocr_initialize(monkeypatch: pytest.MonkeyPatch, seen: dict) -> None:
    def initialize(self: PPOCRv5Engine, **kwargs: object) -> None:
        seen.update(kwargs)

    monkeypatch.setattr(PPOCRv5Engine, "initialize", initialize)


def test_latin_script_selects_ppocr_en(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict = {}
    _stub_ppocr_initialize(monkeypatch, seen)

    engine = OCRFactory.create_engine("en", "Default", backend="onnx")

    assert isinstance(engine, PPOCRv5Engine)
    assert seen == {"lang": "en", "device": "cpu", "use_text_lines": True}
    assert LANG_TO_REC_MODEL["en"] is ModelID.PPOCR_V5_REC_EN_MOBILE


def test_han_script_selects_ppocr_zh_small_rec(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict = {}
    _stub_ppocr_initialize(monkeypatch, seen)

    engine = OCRFactory.create_engine("chinese", "Default", backend="onnx")

    assert isinstance(engine, PPOCRv5Engine)
    assert seen["lang"] == "ch"
    assert LANG_TO_REC_MODEL["ch"] is ModelID.PPOCR_V6_REC_SMALL


def test_japanese_script_selects_manga_ocr_mobile_onnx(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict = {}

    def initialize(self: MangaOCRMobileONNXEngine, **kwargs: object) -> None:
        seen.update(kwargs)

    monkeypatch.setattr(MangaOCRMobileONNXEngine, "initialize", initialize)

    engine = OCRFactory.create_engine("japanese", "Default", backend="onnx")

    assert isinstance(engine, MangaOCRMobileONNXEngine)
    assert seen == {"device": "cpu"}


def test_japanese_free_text_override_selects_ppocr_ja(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict = {}
    _stub_ppocr_initialize(monkeypatch, seen)

    engine = OCRFactory.create_engine("ja", "Default", backend="onnx")

    assert isinstance(engine, PPOCRv5Engine)
    assert seen["lang"] == "ja"
    assert LANG_TO_REC_MODEL["ja"] is ModelID.PPOCR_V6_REC_SMALL

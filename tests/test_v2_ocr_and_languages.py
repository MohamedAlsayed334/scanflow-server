"""Offline tests for v2.4 cross-engine OCR retry, expanded languages, and glossary hints."""

from __future__ import annotations

import io
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from scanflow.app import create_app
from scanflow.config import Config
from scanflow.detection.page_detection import InvalidPageError, prepare_page
from scanflow.jobs import JobManager
from scanflow.ocr.processor import OCRProcessor
from scanflow.pipeline.translation_pipeline import (
    PipelineStages,
    TranslationPipeline,
    format_extra_context_with_glossary,
)
from scanflow.rendering.compositor import render_translation
from scanflow.utils.textblock import TextBlock

PAGE = np.zeros((100, 100, 3), dtype=np.uint8)


def _make_block(
    *,
    script: str = "",
    source_lang: str = "",
    xyxy: tuple[int, int, int, int] = (10, 10, 50, 50),
    direction: str = "",
) -> TextBlock:
    return TextBlock(
        text_bbox=np.array(xyxy, dtype=np.int32),
        script=script,
        source_lang=source_lang,
        direction=direction,
    )


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (100, 80), "white").save(buf, format="PNG")
    return buf.getvalue()


def test_ocr_retry_adopts_fallback_on_empty_or_low_confidence() -> None:
    calls: list[str] = []

    class PrimaryEnglish:
        def process_image(self, img: np.ndarray, blocks: list[TextBlock]) -> list[TextBlock]:
            blocks[0].text = ""
            blocks[0].ocr_confidence = 0.0
            blocks[1].text = "blurry"
            blocks[1].ocr_confidence = 0.2
            blocks[2].text = "clear"
            blocks[2].ocr_confidence = 0.9
            return blocks

    class FallbackLatin:
        def process_image(self, img: np.ndarray, blocks: list[TextBlock]) -> list[TextBlock]:
            assert len(blocks) == 2
            blocks[0].text = "recovered"
            blocks[0].ocr_confidence = 0.7
            blocks[1].text = "crisp"
            blocks[1].ocr_confidence = 0.88
            return blocks

    def factory(bucket: str, ocr_model: str = "Default"):
        calls.append(bucket)
        if bucket == "en":
            return PrimaryEnglish()
        if bucket == "latin":
            return FallbackLatin()
        raise AssertionError(f"unexpected bucket {bucket}")

    b_empty = _make_block(script="Latin")
    b_low = _make_block(script="Latin")
    b_good = _make_block(script="Latin")

    OCRProcessor(
        source_lang="en",
        engine_factory=factory,
        enable_retry=True,
        min_confidence=0.5,
    ).process(PAGE, [b_empty, b_low, b_good])

    assert calls == ["en", "latin"]
    assert b_empty.text == "recovered"
    assert b_low.text == "crisp"
    assert b_low.ocr_confidence == pytest.approx(0.88)
    assert b_good.text == "clear"


def test_ocr_retry_falls_back_when_manga_ocr_init_fails() -> None:
    class PPOCRJa:
        def process_image(self, img: np.ndarray, blocks: list[TextBlock]) -> list[TextBlock]:
            for blk in blocks:
                blk.text = "日本語"
            return blocks

    def factory(bucket: str, ocr_model: str = "Default"):
        if bucket == "japanese":
            raise RuntimeError("manga-ocr missing")
        if bucket == "ja":
            return PPOCRJa()
        raise AssertionError(bucket)

    blk = _make_block(script="Japanese")
    OCRProcessor(source_lang="ja", engine_factory=factory, enable_retry=True).process(PAGE, [blk])
    assert blk.text == "日本語"


def test_ocr_processor_routes_expanded_v2_source_languages() -> None:
    seen: list[str] = []

    class Recording:
        def __init__(self, bucket: str) -> None:
            self.bucket = bucket

        def process_image(self, img: np.ndarray, blocks: list[TextBlock]) -> list[TextBlock]:
            for blk in blocks:
                blk.text = self.bucket
            return blocks

    def factory(bucket: str, ocr_model: str = "Default"):
        seen.append(bucket)
        return Recording(bucket)

    for source_lang, expected_bucket in (("ko", "korean"), ("ru", "cyrillic"), ("fr", "latin")):
        blk = _make_block()
        OCRProcessor(source_lang=source_lang, engine_factory=factory).process(PAGE, [blk])
        assert blk.text == expected_bucket
    assert seen == ["korean", "cyrillic", "latin"]


def test_prepare_page_v2_source_languages_and_script_mapping() -> None:
    class StubDetector:
        def __init__(self, blocks: list[TextBlock]) -> None:
            self._blocks = blocks

        def detect(self, page: np.ndarray) -> list[TextBlock]:
            return list(self._blocks)

    class StubScriptDetector:
        def __init__(self, script: str) -> None:
            self._script = script

        def detect_block_script(self, page: np.ndarray, block: TextBlock) -> str:
            return self._script

    with pytest.raises(InvalidPageError):
        prepare_page(
            _png_bytes(),
            source_lang="ko",
            detector=StubDetector([_make_block()]),
        )

    explicit = prepare_page(
        _png_bytes(),
        source_lang="ko",
        detector=StubDetector([_make_block()]),
        allow_v2_languages=True,
    )
    assert explicit.detected_source_lang == "ko"

    auto_ko = prepare_page(
        _png_bytes(),
        source_lang=None,
        detector=StubDetector([_make_block()]),
        script_detector=StubScriptDetector("Hangul"),
        allow_v2_languages=True,
    )
    assert auto_ko.detected_source_lang == "ko"


def test_render_translation_supports_v2_targets_when_opted_in() -> None:
    from PySide6.QtWidgets import QApplication

    os_env_app = QApplication.instance() or QApplication([])
    assert os_env_app is not None
    page = np.full((180, 140, 3), 255, dtype=np.uint8)
    block = _make_block(xyxy=(20, 20, 120, 160), direction="vertical")
    block.translation = "日本語縦書き"

    with pytest.raises(ValueError):
        render_translation(page, [block], target_lang="ja")

    rendered = render_translation(page, [block], target_lang="ja", allow_v2_targets=True)
    assert rendered.png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    assert rendered.text_block_count == 1
    assert rendered.text_blocks[0].vertical is True


def test_glossary_formatting_and_v2_job_language_and_glossary_wiring() -> None:
    combined = format_extra_context_with_glossary("Action manga", {"Senpai": "أستاذ"})
    assert combined is not None
    assert "Action manga" in combined
    assert "- Senpai => أستاذ" in combined

    seen: dict[str, object] = {}

    def prepare(data, *, source_lang, max_upload_bytes, allow_v2_languages=False):
        seen["allow_v2_prepare"] = allow_v2_languages
        return SimpleNamespace(
            page=np.full((80, 100, 3), 255, dtype=np.uint8),
            text_blocks=[_make_block(source_lang="ko")],
            source_lang="ko",
            detected_source_lang="ko",
        )

    def recognize(page, text_blocks, *, source_lang, enable_retry=False, min_confidence=0.5):
        seen["enable_retry"] = enable_retry
        text_blocks[0].text = "안녕"
        return text_blocks

    def translate(texts, *, source_lang, target_lang, extra_context):
        seen["extra_context"] = extra_context
        seen["target_lang"] = target_lang
        return ["こんにちは"]

    def erase(page, text_blocks):
        return page

    def render(page, text_blocks, *, target_lang, allow_v2_targets=False):
        seen["allow_v2_render"] = allow_v2_targets
        return SimpleNamespace(png_bytes=b"\x89PNG\r\n\x1a\nv2", text_block_count=1)

    config = Config(
        model_dir=Path("models"),
        qt_qpa_platform="offscreen",
        translator_provider="scanflow.translation.stub.StubTranslator",
        openai_base_url="https://example.test/v1",
        openai_model="test-model",
        openai_api_key=None,
        request_timeout_seconds=10.0,
        max_upload_bytes=1024 * 1024,
    )
    stages = PipelineStages(
        prepare_page=prepare,
        recognize=recognize,
        translate=translate,
        erase=erase,
        render=render,
        cleanup=lambda: None,
    )
    pipeline = TranslationPipeline(config, stages=stages)
    manager = JobManager(pipeline)
    app = create_app(config, pipeline=pipeline, job_manager=manager)

    try:
        with TestClient(app) as client:
            bad = client.post(
                "/v2/jobs",
                files={"file": ("p.png", _png_bytes(), "image/png")},
                data={"target_lang": "ja", "glossary": "not-json"},
            )
            assert bad.status_code == 400

            sub = client.post(
                "/v2/jobs",
                files={"file": ("p.png", _png_bytes(), "image/png")},
                data={
                    "target_lang": "ja",
                    "source_lang": "ko",
                    "extra_context": "chapter 2",
                    "ocr_retry": "true",
                    "glossary": '{"안녕": "やあ"}',
                },
            )
            assert sub.status_code == 202
            job_id = sub.json()["job_id"]
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                st = client.get(f"/v2/jobs/{job_id}").json()
                if st["status"] == "completed":
                    break
                time.sleep(0.01)
            assert st["status"] == "completed"
            assert seen["allow_v2_prepare"] is True
            assert seen["allow_v2_render"] is True
            assert seen["enable_retry"] is True
            assert seen["target_lang"] == "ja"
            assert "chapter 2" in str(seen["extra_context"])
            assert "- 안녕 => やあ" in str(seen["extra_context"])
    finally:
        manager.shutdown()

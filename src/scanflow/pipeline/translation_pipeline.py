"""Synchronous orchestration of the Page translation stages."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Protocol

import numpy as np

from ..config import Config
from ..detection.factory import DetectionEngineFactory
from ..detection.page_detection import PreparedPage, prepare_page
from ..detection.script_detection import ScriptDetector
from ..ocr.factory import OCRFactory
from ..ocr.processor import OCRProcessor
from ..rendering.compositor import RenderedPage, render_translation
from ..translation import Translator, load_translator
from ..utils.textblock import TextBlock
from .inpainting_stage import erase_original_text

logger = logging.getLogger(__name__)

SUPPORTED_TARGET_LANGS = frozenset({"en", "ar"})
SUPPORTED_SOURCE_LANGS = frozenset({"en", "zh", "ja"})


class TranslationPipelineError(Exception):
    """An API-visible Page translation failure."""

    status_code = 500


class NoTextDetectedError(TranslationPipelineError):
    """No Text blocks or source text were detected on the Page."""

    status_code = 422


class TranslationFailedError(TranslationPipelineError):
    """The Translator could not produce one translation per source text."""

    status_code = 504


class RequestTimeoutError(TranslationPipelineError):
    """The Page exceeded its wall-clock budget."""

    status_code = 504


@dataclass(frozen=True)
class TranslationRequest:
    """One Page submitted for translation."""

    page_bytes: bytes
    target_lang: str
    source_lang: str | None = None
    extra_context: str | None = None


@dataclass(frozen=True)
class TranslationResult:
    """The complete translated Page and its response headers."""

    png_bytes: bytes
    detected_source_lang: str
    text_block_count: int


class PreparePageStage(Protocol):
    def __call__(
        self, page_bytes: bytes, *, source_lang: str | None, max_upload_bytes: int
    ) -> PreparedPage: ...


class RecognizeStage(Protocol):
    def __call__(
        self,
        image: np.ndarray,
        text_blocks: list[TextBlock],
        *,
        source_lang: str | None,
    ) -> Sequence[TextBlock]: ...


class TranslateStage(Protocol):
    def __call__(
        self,
        texts: list[str],
        *,
        source_lang: str | None,
        target_lang: str,
        extra_context: str | None,
    ) -> Sequence[str]: ...


class EraseStage(Protocol):
    def __call__(
        self, image: np.ndarray, text_blocks: Sequence[TextBlock]
    ) -> np.ndarray: ...


class RenderStage(Protocol):
    def __call__(
        self,
        image: np.ndarray,
        text_blocks: Sequence[TextBlock],
        *,
        target_lang: str,
    ) -> RenderedPage: ...


def _default_prepare_page(
    page_bytes: bytes, *, source_lang: str | None, max_upload_bytes: int
) -> PreparedPage:
    script_detector = ScriptDetector() if source_lang is None else None
    try:
        return prepare_page(
            page_bytes,
            source_lang=source_lang,
            max_upload_bytes=max_upload_bytes,
            script_detector=script_detector,
        )
    finally:
        if script_detector is not None:
            script_detector.close()


def _default_recognize(
    image: np.ndarray, text_blocks: list[TextBlock], *, source_lang: str | None
) -> Sequence[TextBlock]:
    return OCRProcessor(source_lang=source_lang or "Auto").process(
        image, text_blocks
    )


def _translate_with_provider(
    config: Config,
    texts: list[str],
    *,
    source_lang: str | None,
    target_lang: str,
    extra_context: str | None,
) -> Sequence[str]:
    translator: Translator = load_translator(config)
    try:
        return translator.translate(
            texts,
            source_lang=source_lang,
            target_lang=target_lang,
            extra_context=extra_context,
        )
    finally:
        close = getattr(translator, "close", None)
        if callable(close):
            close()


def _default_translate(
    texts: list[str],
    *,
    source_lang: str | None,
    target_lang: str,
    extra_context: str | None,
) -> Sequence[str]:
    raise TranslationFailedError("no translation provider is configured")


def release_models() -> None:
    """Unload the ONNX sessions cached by detection and OCR after a request."""
    for factory in (DetectionEngineFactory, OCRFactory):
        factory.release_all()


@dataclass(frozen=True)
class PipelineStages:
    """Model-bearing boundaries; each can be replaced by a stub in tests."""

    prepare_page: PreparePageStage = _default_prepare_page
    recognize: RecognizeStage = _default_recognize
    translate: TranslateStage = _default_translate
    erase: EraseStage = erase_original_text
    render: RenderStage = render_translation
    cleanup: Callable[[], None] = release_models

    @classmethod
    def for_config(cls, config: Config) -> "PipelineStages":
        return cls(translate=partial(_translate_with_provider, config))


class TranslationPipeline:
    """Run the Page stages in order within one hard wall-clock budget."""

    def __init__(
        self,
        config: Config,
        *,
        stages: PipelineStages | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self.stages = stages or PipelineStages.for_config(config)
        self._clock = clock

    def translate(self, request: TranslationRequest) -> TranslationResult:
        deadline = self._clock() + self.config.request_timeout_seconds

        def check_deadline() -> None:
            if self._clock() >= deadline:
                raise RequestTimeoutError("Page translation exceeded the time limit")

        try:
            check_deadline()
            prepared = self.stages.prepare_page(
                request.page_bytes,
                source_lang=request.source_lang,
                max_upload_bytes=self.config.max_upload_bytes,
            )
            check_deadline()
            if not prepared.text_blocks:
                raise NoTextDetectedError("no Text blocks detected on the Page")

            self.stages.recognize(
                prepared.image, prepared.text_blocks, source_lang=prepared.source_lang or None
            )
            check_deadline()
            source_blocks = [
                block
                for block in prepared.text_blocks
                if (getattr(block, "text", "") or "").strip()
            ]
            if not source_blocks:
                raise NoTextDetectedError("no source text detected on the Page")

            try:
                translations = self.stages.translate(
                    [block.text for block in source_blocks],
                    source_lang=prepared.source_lang or None,
                    target_lang=request.target_lang,
                    extra_context=request.extra_context,
                )
            except TranslationPipelineError:
                raise
            except Exception as exc:
                raise TranslationFailedError("translation failed") from exc
            check_deadline()
            if len(translations) != len(source_blocks):
                raise TranslationFailedError(
                    "translation count does not match the source Text blocks"
                )

            for block, translation in zip(source_blocks, translations):
                block.translation = (translation or "").strip()
                block.target_lang = request.target_lang

            cleaned_page = self.stages.erase(prepared.image, prepared.text_blocks)
            check_deadline()
            rendered_page = self.stages.render(
                cleaned_page, prepared.text_blocks, target_lang=request.target_lang
            )
            check_deadline()
            return TranslationResult(
                png_bytes=rendered_page.png_bytes,
                detected_source_lang=prepared.detected_source_lang,
                text_block_count=rendered_page.text_block_count,
            )
        finally:
            try:
                self.stages.cleanup()
            except Exception:
                logger.exception("could not unload Page translation models")

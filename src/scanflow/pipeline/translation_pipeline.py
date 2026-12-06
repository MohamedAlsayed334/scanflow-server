"""Synchronous orchestration of the Page translation stages."""

from __future__ import annotations

import inspect
import logging
import os
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from queue import Empty, Queue
from typing import Any, Protocol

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
from .inpainting_stage import erase_original_text, release_cached_inpainters

logger = logging.getLogger(__name__)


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
    ocr_retry: bool | None = None
    allow_v2_languages: bool = False
    glossary: Mapping[str, str] | None = None
    inpaint_model: str | None = None
    font_family: str | None = None


@dataclass(frozen=True)
class TranslationResult:
    """The complete translated Page and its response headers."""

    png_bytes: bytes
    detected_source_lang: str
    text_block_count: int
    inpaint_model: str = ""
    font_family: str = ""


class PreparePageStage(Protocol):
    def __call__(
        self, page_bytes: bytes, *, source_lang: str | None, max_upload_bytes: int
    ) -> PreparedPage: ...


class RecognizeStage(Protocol):
    def __call__(
        self,
        page: np.ndarray,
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
    def __call__(self, page: np.ndarray, text_blocks: Sequence[TextBlock]) -> np.ndarray: ...


class RenderStage(Protocol):
    def __call__(
        self,
        page: np.ndarray,
        text_blocks: Sequence[TextBlock],
        *,
        target_lang: str,
    ) -> RenderedPage: ...


_SCRIPT_DETECTOR_LOCK = threading.Lock()
_CACHED_SCRIPT_DETECTOR: ScriptDetector | None = None


def _get_cached_script_detector() -> ScriptDetector:
    global _CACHED_SCRIPT_DETECTOR
    with _SCRIPT_DETECTOR_LOCK:
        if _CACHED_SCRIPT_DETECTOR is None:
            _CACHED_SCRIPT_DETECTOR = ScriptDetector()
        return _CACHED_SCRIPT_DETECTOR


def _release_cached_script_detector() -> None:
    global _CACHED_SCRIPT_DETECTOR
    with _SCRIPT_DETECTOR_LOCK:
        detector = _CACHED_SCRIPT_DETECTOR
        _CACHED_SCRIPT_DETECTOR = None
    if detector is not None:
        detector.close()


def _default_prepare_page(
    page_bytes: bytes,
    *,
    source_lang: str | None,
    max_upload_bytes: int,
    allow_v2_languages: bool = False,
    keep_models_loaded: bool = False,
) -> PreparedPage:
    script_detector: ScriptDetector | None = None
    owns_detector = False
    if source_lang is None:
        if keep_models_loaded:
            script_detector = _get_cached_script_detector()
        else:
            script_detector = ScriptDetector()
            owns_detector = True
    try:
        return prepare_page(
            page_bytes,
            source_lang=source_lang,
            max_upload_bytes=max_upload_bytes,
            script_detector=script_detector,
            allow_v2_languages=allow_v2_languages,
        )
    finally:
        if owns_detector and script_detector is not None:
            script_detector.close()


def _default_recognize(
    page: np.ndarray,
    text_blocks: list[TextBlock],
    *,
    source_lang: str | None,
    enable_retry: bool = False,
    min_confidence: float = 0.5,
) -> Sequence[TextBlock]:
    return OCRProcessor(
        source_lang=source_lang or "Auto",
        enable_retry=enable_retry,
        min_confidence=min_confidence,
    ).process(page, text_blocks)


def format_extra_context_with_glossary(
    extra_context: str | None, glossary: Mapping[str, str] | None
) -> str | None:
    """Append structured glossary hints to ``extra_context`` for translators."""
    parts: list[str] = []
    if extra_context and extra_context.strip():
        parts.append(extra_context.strip())
    if glossary:
        lines = [f"- {src} => {dst}" for src, dst in glossary.items()]
        parts.append("Glossary (prefer these translations):\n" + "\n".join(lines))
    return "\n\n".join(parts) if parts else None


def _filter_supported_kwargs(
    fn: Callable[..., Any], optional_kwargs: dict[str, Any]
) -> dict[str, Any]:
    """Forward optional v2 kwargs only when the stage callable accepts them."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return {}
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return optional_kwargs
    return {k: v for k, v in optional_kwargs.items() if k in params}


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
    """Final safety net: unload any cached detection/OCR/inpainting engine left behind."""
    for factory in (DetectionEngineFactory, OCRFactory):
        _safe_release(factory.__name__, factory.release_all)
    _safe_release("ScriptDetector", _release_cached_script_detector)
    _safe_release("Inpainters", release_cached_inpainters)


def release_inpainter_resources() -> None:
    """The erase stage closes its LaMa handler in its own finally block."""
    # No process-wide inpainter cache exists; the stage owns the session.


def release_renderer_resources() -> None:
    """The render stage closes its Qt renderer in its own finally block."""
    # QApplication is shared across requests; only per-render resources are closed.


def _safe_release(name: str, release: Callable[[], None]) -> None:
    """Call a release hook without letting a stub or engine failure abort a request."""
    try:
        release()
    except Exception:
        logger.exception("could not release %s resources", name)


@dataclass(frozen=True)
class PipelineStages:
    """Model-bearing boundaries; each can be replaced by a stub in tests."""

    prepare_page: PreparePageStage = _default_prepare_page
    recognize: RecognizeStage = _default_recognize
    translate: TranslateStage = _default_translate
    erase: EraseStage = erase_original_text
    render: RenderStage = render_translation
    release_detection: Callable[[], None] = DetectionEngineFactory.release_all
    release_ocr: Callable[[], None] = OCRFactory.release_all
    release_inpainter: Callable[[], None] = release_inpainter_resources
    release_renderer: Callable[[], None] = release_renderer_resources
    cleanup: Callable[[], None] = release_models

    @classmethod
    def for_config(cls, config: Config) -> "PipelineStages":
        return cls(translate=partial(_translate_with_provider, config))


class TranslationPipeline:
    """Run the Page stages inside a hard wall-clock budget for the whole request."""

    def __init__(
        self,
        config: Config,
        *,
        stages: PipelineStages | None = None,
    ) -> None:
        self.config = config
        self.stages = stages or PipelineStages.for_config(config)
        if config.ort_intra_op_threads > 0:
            os.environ["ORT_INTRA_OP_THREADS"] = str(config.ort_intra_op_threads)

    @staticmethod
    def _check_cancelled(cancelled: threading.Event) -> None:
        if cancelled.is_set():
            raise RequestTimeoutError("Page translation exceeded the time limit")

    def _run_model_stage(
        self,
        name: str,
        stage: Callable[..., Any],
        release: Callable[[], None],
        cancelled: threading.Event,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        self._check_cancelled(cancelled)
        try:
            return stage(*args, **kwargs)
        finally:
            if not self.config.keep_models_loaded:
                _safe_release(name, release)

    def _run_stages(
        self, request: TranslationRequest, cancelled: threading.Event
    ) -> TranslationResult:
        prepare_extra = _filter_supported_kwargs(
            self.stages.prepare_page,
            {
                "allow_v2_languages": request.allow_v2_languages,
                "keep_models_loaded": self.config.keep_models_loaded,
            },
        )
        prepared = self._run_model_stage(
            "detection",
            self.stages.prepare_page,
            self.stages.release_detection,
            cancelled,
            request.page_bytes,
            source_lang=request.source_lang,
            max_upload_bytes=self.config.max_upload_bytes,
            **prepare_extra,
        )
        if not prepared.text_blocks:
            raise NoTextDetectedError("no Text blocks detected on the Page")

        enable_retry = (
            request.ocr_retry if request.ocr_retry is not None else self.config.ocr_retry_enabled
        )
        ocr_extra = _filter_supported_kwargs(
            self.stages.recognize,
            {
                "enable_retry": enable_retry,
                "min_confidence": self.config.ocr_min_confidence,
            },
        )
        self._run_model_stage(
            "OCR",
            self.stages.recognize,
            self.stages.release_ocr,
            cancelled,
            prepared.page,
            prepared.text_blocks,
            source_lang=prepared.source_lang or None,
            **ocr_extra,
        )
        source_blocks = [
            block for block in prepared.text_blocks if (getattr(block, "text", "") or "").strip()
        ]
        if not source_blocks:
            raise NoTextDetectedError("no source text detected on the Page")

        self._check_cancelled(cancelled)
        effective_context = format_extra_context_with_glossary(
            request.extra_context, request.glossary
        )
        try:
            translations = self.stages.translate(
                [block.text for block in source_blocks],
                source_lang=prepared.source_lang or None,
                target_lang=request.target_lang,
                extra_context=effective_context,
            )
        except TranslationPipelineError:
            raise
        except Exception as exc:
            raise TranslationFailedError("translation failed") from exc
        self._check_cancelled(cancelled)
        if len(translations) != len(source_blocks):
            raise TranslationFailedError("translation count does not match the source Text blocks")

        for block, translation in zip(source_blocks, translations):
            block.translation = (translation or "").strip()
            block.target_lang = request.target_lang

        chosen_inpaint_model = request.inpaint_model or self.config.inpaint_model
        erase_extra = _filter_supported_kwargs(
            self.stages.erase,
            {
                "inpaint_model": chosen_inpaint_model,
                "keep_model_loaded": self.config.keep_models_loaded,
            },
        )
        cleaned_page = self._run_model_stage(
            "inpainting",
            self.stages.erase,
            self.stages.release_inpainter,
            cancelled,
            prepared.page,
            prepared.text_blocks,
            **erase_extra,
        )
        render_extra = _filter_supported_kwargs(
            self.stages.render,
            {
                "allow_v2_targets": request.allow_v2_languages,
                "font_family": request.font_family or "",
                "auto_install_fonts": self.config.auto_install_fonts,
                "auto_text_color": self.config.auto_text_color,
            },
        )
        rendered_page = self._run_model_stage(
            "rendering",
            self.stages.render,
            self.stages.release_renderer,
            cancelled,
            cleaned_page,
            prepared.text_blocks,
            target_lang=request.target_lang,
            **render_extra,
        )
        self._check_cancelled(cancelled)
        return TranslationResult(
            png_bytes=rendered_page.png_bytes,
            detected_source_lang=prepared.detected_source_lang,
            text_block_count=rendered_page.text_block_count,
            inpaint_model=chosen_inpaint_model,
            font_family=getattr(rendered_page, "font_family", "") or (request.font_family or ""),
        )

    def translate(self, request: TranslationRequest) -> TranslationResult:
        """Return the translated Page or raise 504 before the budget expires.

        The stage chain runs in a daemon worker so a blocking detector, OCR,
        inpainting or rendering call cannot overrun the request. A timed-out
        worker is cancelled between stages and its result is never returned,
        so no partial Page can escape.
        """
        cancelled = threading.Event()
        outcome: Queue[tuple[str, object]] = Queue(maxsize=1)

        def run() -> None:
            try:
                outcome.put(("result", self._run_stages(request, cancelled)))
            except BaseException as exc:
                outcome.put(("error", exc))
            finally:
                if not self.config.keep_models_loaded:
                    _safe_release("Page translation", self.stages.cleanup)

        worker = threading.Thread(target=run, name="page-translation", daemon=True)
        worker.start()
        worker.join(timeout=max(0.0, self.config.request_timeout_seconds))
        if worker.is_alive():
            cancelled.set()
            raise RequestTimeoutError("Page translation exceeded the time limit")

        try:
            kind, payload = outcome.get_nowait()
        except Empty as exc:
            raise RequestTimeoutError("Page translation worker stopped") from exc
        if kind == "error":
            raise payload
        return payload  # type: ignore[return-value]

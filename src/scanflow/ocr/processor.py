"""High-level OCR stage: fill each Text block using its Script."""

from __future__ import annotations

import logging
from typing import Protocol

import numpy as np

from scanflow.utils.language_utils import (
    get_dominant_page_script,
    get_ocr_bucket_for_script,
    language_codes,
    normalize_script,
    source_lang_for_script,
)
from scanflow.utils.textblock import TextBlock

from .base import OCREngine
from .factory import OCRFactory

logger = logging.getLogger(__name__)

_OVERRIDE_HEIGHT_RATIO = 0.30
_OVERRIDE_WIDTH_RATIO = 0.50

# OCR factory buckets for the Source languages supported by v1 and v2.
_BUCKET_BY_SOURCE_LANG = {
    "en": "en",  # PPOCR-en
    "zh": "chinese",  # PPOCR-zh (PP-OCRv6 small recognition)
    "ja": "japanese",  # MangaOCR mobile ONNX
    "ko": "korean",  # PPOCR-ko
    "ru": "cyrillic",  # PPOCR-eslav
    "fr": "latin",  # PPOCR-latin
    "de": "latin",
    "es": "latin",
}
_SOURCE_LANG_BY_BUCKET = {
    "en": "en",
    "latin": "en",
    "chinese": "zh",
    "japanese": "ja",
    "ja": "ja",  # PPOCR-ja for large Japanese Free text
    "korean": "ko",
    "cyrillic": "ru",
}
_FALLBACK_BUCKETS = {
    "japanese": "ja",
    "ja": "japanese",
    "chinese": "en",
    "en": "latin",
    "latin": "en",
    "korean": "en",
    "cyrillic": "en",
}


class EngineFactory(Protocol):
    """Creates an OCR engine for a factory bucket (the ONNX model boundary)."""

    def __call__(self, bucket: str, ocr_model: str) -> OCREngine: ...


def _default_engine_factory(bucket: str, ocr_model: str) -> OCREngine:
    return OCRFactory.create_engine(bucket, ocr_model, backend="onnx")


def _should_override_to_ppocr(blk: TextBlock, image_width: int, image_height: int) -> bool:
    """Return whether Japanese Free text is too large for MangaOCR."""
    if blk.text_class != "text_free" or blk.xyxy is None:
        return False
    x1, y1, x2, y2 = blk.xyxy[:4]
    return (y2 - y1) / image_height > _OVERRIDE_HEIGHT_RATIO or (
        x2 - x1
    ) / image_width > _OVERRIDE_WIDTH_RATIO


class OCRProcessor:
    """Recognize source text in the Text blocks of a Page."""

    def __init__(
        self,
        source_lang: str | None = "Auto",
        ocr_model: str = "Default",
        language_map: dict | None = None,
        engine_factory: EngineFactory | None = None,
        *,
        enable_retry: bool = False,
        min_confidence: float = 0.5,
    ):
        self.language_map = language_map or {}
        self._engine_factory: EngineFactory = engine_factory or _default_engine_factory
        self.enable_retry = enable_retry
        self.min_confidence = min_confidence
        self.source_lang = ""
        self.source_lang_english = ""
        self.ocr_key = ocr_model
        self.initialize(source_lang, ocr_model, language_map)

    def initialize(
        self,
        source_lang: str | None = "Auto",
        ocr_model: str = "Default",
        language_map: dict | None = None,
    ) -> None:
        """Configure the processor without loading any OCR model."""
        if language_map is not None:
            self.language_map = language_map
        resolved_source_lang = source_lang or "Auto"
        self.source_lang = resolved_source_lang
        self.source_lang_english = self.language_map.get(resolved_source_lang, resolved_source_lang)
        self.ocr_key = ocr_model

    def process(self, img: np.ndarray, blk_list: list[TextBlock]) -> list[TextBlock]:
        """Recognize text in the supplied Text blocks and return them filled."""
        page_source_lang = self.source_lang_english
        dominant_script = (
            get_dominant_page_script(blk_list) if page_source_lang in ("Auto", "") else ""
        )

        groups: dict[str, list[TextBlock]] = {}
        for blk in blk_list:
            bucket = self._bucket_for_block(blk, page_source_lang, dominant_script)
            blk.source_lang = _SOURCE_LANG_BY_BUCKET.get(bucket, "")
            groups.setdefault(bucket, []).append(blk)

        for bucket, blks in groups.items():
            try:
                engine = self._engine_factory(bucket, self.ocr_key)
            except Exception:
                if bucket != "japanese":
                    raise
                if self.enable_retry:
                    fallback = _FALLBACK_BUCKETS.get(bucket)
                    if fallback:
                        logger.warning(
                            "MangaOCR mobile ONNX failed to initialize; retrying with %s",
                            fallback,
                        )
                        self._engine_factory(fallback, self.ocr_key).process_image(img, blks)
                        continue
                # v1 default: leave Text blocks empty rather than cross-engine fallback.
                logger.exception("MangaOCR mobile ONNX could not be initialized")
                for blk in blks:
                    blk.text = ""
                continue

            if bucket == "japanese":
                self._dispatch_japanese(img, blks, engine)
            else:
                engine.process_image(img, blks)

            if self.enable_retry:
                self._retry_low_confidence_blocks(img, blks, bucket)

        return blk_list

    def _needs_retry(self, blk: TextBlock) -> bool:
        if not (getattr(blk, "text", "") or "").strip():
            return True
        conf = getattr(blk, "ocr_confidence", None)
        return conf is not None and float(conf) < self.min_confidence

    def _retry_low_confidence_blocks(
        self, img: np.ndarray, blks: list[TextBlock], primary_bucket: str
    ) -> None:
        candidates = [blk for blk in blks if self._needs_retry(blk)]
        if not candidates:
            return
        fallback_bucket = _FALLBACK_BUCKETS.get(primary_bucket)
        if not fallback_bucket:
            return
        try:
            fallback_engine = self._engine_factory(fallback_bucket, self.ocr_key)
        except Exception:
            logger.debug("OCR retry engine %s could not be initialized", fallback_bucket)
            return

        scratch: list[TextBlock] = []
        for blk in candidates:
            copy_blk = blk.deep_copy()
            copy_blk.text = ""
            copy_blk.texts = []
            copy_blk.ocr_confidence = None
            scratch.append(copy_blk)

        fallback_engine.process_image(img, scratch)
        for original, retried in zip(candidates, scratch):
            retried_text = (getattr(retried, "text", "") or "").strip()
            if not retried_text:
                continue
            orig_text = (getattr(original, "text", "") or "").strip()
            orig_conf = getattr(original, "ocr_confidence", None)
            retried_conf = getattr(retried, "ocr_confidence", None)
            should_adopt = not orig_text or (
                retried_conf is not None
                and (orig_conf is None or float(retried_conf) > float(orig_conf))
            )
            if should_adopt:
                original.text = retried.text
                original.texts = list(getattr(retried, "texts", []) or [])
                original.ocr_confidence = retried_conf

    def _bucket_for_block(self, blk: TextBlock, page_source_lang: str, dominant_script: str) -> str:
        # An explicit Source language from the request is authoritative: a
        # Script observed on one Text block must not silently reroute it.
        if page_source_lang not in ("Auto", ""):
            return _bucket_for_source_lang(page_source_lang)

        script = normalize_script(getattr(blk, "script", ""))
        script_lang = source_lang_for_script(script)
        if script_lang:
            return _bucket_for_source_lang(script_lang)

        block_source_lang = getattr(blk, "source_lang", "")
        if block_source_lang not in ("Auto", ""):
            return _bucket_for_source_lang(block_source_lang)

        # scanflow's Auto path uses an area-dominant Script, then its standard
        # fallback for a Script it cannot route.
        if dominant_script:
            dominant_lang = source_lang_for_script(dominant_script)
            if dominant_lang:
                return _bucket_for_source_lang(dominant_lang)
        return get_ocr_bucket_for_script(script)

    def _dispatch_japanese(
        self, img: np.ndarray, blk_list: list[TextBlock], engine: OCREngine
    ) -> None:
        """Send oversized Japanese Free text to PPOCR-ja, the rest to MangaOCR."""
        height, width = img.shape[:2]
        override: list[TextBlock] = []
        normal: list[TextBlock] = []
        for blk in blk_list:
            if _should_override_to_ppocr(blk, width, height):
                override.append(blk)
            else:
                normal.append(blk)

        if override:
            self._engine_factory("ja", self.ocr_key).process_image(img, override)
        if normal:
            engine.process_image(img, normal)


def _bucket_for_source_lang(source_lang: str) -> str:
    code = language_codes.get(source_lang, source_lang).lower()
    if code.startswith("zh"):
        return "chinese"
    if code.startswith("ja"):
        return "japanese"
    return _BUCKET_BY_SOURCE_LANG.get(code, "en")

"""Prepare an uploaded Page and detect its Text blocks and Source language."""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO

import numpy as np
from PIL import Image, UnidentifiedImageError

from ..detection.processor import TextBlockDetector
from ..detection.script_detection import ScriptDetector
from ..languages import SUPPORTED_SOURCE_LANGS, V2_SUPPORTED_SOURCE_LANGS
from ..utils.language_utils import source_lang_for_script, v2_source_lang_for_script
from ..utils.textblock import TextBlock

MAX_PAGE_LONG_SIDE = 1600
MAX_PAGE_BYTES = 20 * 1024 * 1024
SUPPORTED_PAGE_FORMATS = frozenset({"PNG", "JPEG", "WEBP"})


class InvalidPageError(ValueError):
    """The uploaded bytes are not a valid Page for translation."""


@dataclass
class PreparedPage:
    """A resized Page with its detected Text blocks and resolved Source language."""

    page: np.ndarray
    text_blocks: list[TextBlock]
    source_lang: str

    @property
    def detected_source_lang(self) -> str:
        """Source language value for the ``X-Detected-Source-Lang`` header."""
        return self.source_lang


def decode_page(data: bytes, max_upload_bytes: int = MAX_PAGE_BYTES) -> np.ndarray:
    """Validate uploaded bytes and decode them to a capped RGB Page."""
    if not data:
        raise InvalidPageError("Page is empty")
    if len(data) > max_upload_bytes:
        raise InvalidPageError("Page exceeds the upload limit")

    try:
        with Image.open(BytesIO(data)) as page:
            if page.format not in SUPPORTED_PAGE_FORMATS:
                raise InvalidPageError(f"Unsupported Page format: {page.format}")
            page.load()
            if page.width <= 0 or page.height <= 0:
                raise InvalidPageError("Page has no pixels")
            rgb_page = page.convert("RGB")
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        if isinstance(exc, InvalidPageError):
            raise
        raise InvalidPageError("Page could not be decoded") from exc

    long_side = max(rgb_page.size)
    if long_side > MAX_PAGE_LONG_SIDE:
        scale = MAX_PAGE_LONG_SIDE / long_side
        size = tuple(max(1, round(side * scale)) for side in rgb_page.size)
        rgb_page = rgb_page.resize(size, Image.Resampling.LANCZOS)

    return np.asarray(rgb_page)


def _block_area(block: TextBlock) -> float:
    x1, y1, x2, y2 = block.xyxy
    return max(0.0, float(x2 - x1)) * max(0.0, float(y2 - y1))


def _detect_source_lang(
    page: np.ndarray,
    text_blocks: list[TextBlock],
    script_detector: ScriptDetector,
    *,
    allow_v2_languages: bool = False,
) -> str:
    """Detect each Script and return the area-dominant Source language."""
    area_by_lang: dict[str, float] = {}
    resolver = v2_source_lang_for_script if allow_v2_languages else source_lang_for_script
    for block in text_blocks:
        try:
            block.script = script_detector.detect_block_script(page, block)
        except Exception:
            block.script = ""
        lang = resolver(block.script)
        if lang:
            area_by_lang[lang] = area_by_lang.get(lang, 0.0) + _block_area(block)
    return max(area_by_lang, key=area_by_lang.get) if area_by_lang else ""


def prepare_page(
    data: bytes,
    *,
    source_lang: str | None = None,
    max_upload_bytes: int = MAX_PAGE_BYTES,
    detector: TextBlockDetector | None = None,
    detector_session: object | None = None,
    script_detector: ScriptDetector | None = None,
    allow_v2_languages: bool = False,
) -> PreparedPage:
    """Decode a Page, detect its Text blocks and resolve its Source language."""
    allowed = V2_SUPPORTED_SOURCE_LANGS if allow_v2_languages else SUPPORTED_SOURCE_LANGS
    if source_lang is not None and source_lang not in allowed:
        raise InvalidPageError(f"Unsupported Source language: {source_lang}")

    page = decode_page(data, max_upload_bytes)
    detector = detector or TextBlockDetector(session=detector_session)
    text_blocks = detector.detect(page)

    if source_lang:
        resolved_source_lang = source_lang
    elif text_blocks:
        resolved_source_lang = _detect_source_lang(
            page,
            text_blocks,
            script_detector or ScriptDetector(),
            allow_v2_languages=allow_v2_languages,
        )
    else:
        resolved_source_lang = ""

    for block in text_blocks:
        block.source_lang = resolved_source_lang

    return PreparedPage(
        page=page,
        text_blocks=text_blocks,
        source_lang=resolved_source_lang,
    )

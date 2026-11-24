"""High-level OCR processor with script-bucket routing."""

import numpy as np

from scanflow.utils.textblock import TextBlock
from scanflow.utils.language_utils import (
    language_codes,
    get_lang_code_for_script,
    get_ocr_bucket_for_script,
    get_dominant_page_script,
    is_supported_script,
    normalize_script,
)
from .factory import OCRFactory

_MANGA_OCR_CLASS_NAMES = {"MangaOCRMobileONNXEngine"}


def _should_override_to_ppocr(blk: TextBlock, image_width: int, image_height: int) -> bool:
    if blk.text_class != "text_free" or blk.xyxy is None:
        return False
    x1, y1, x2, y2 = blk.xyxy[:4]
    return (y2 - y1) / image_height > 0.30 or (x2 - x1) / image_width > 0.50


class OCRProcessor:
    """Process text blocks with the appropriate local OCR engine."""

    def __init__(
        self,
        source_lang: str = "English",
        ocr_model: str = "Default",
        language_map: dict | None = None,
    ):
        self.language_map = language_map or {}
        self.source_lang = None
        self.source_lang_english = None
        self.ocr_key = ocr_model
        self.initialize(source_lang, ocr_model, language_map)

    def initialize(
        self,
        source_lang: str = "English",
        ocr_model: str = "Default",
        language_map: dict | None = None,
    ) -> None:
        """Configure the processor without any GUI state."""
        if language_map is not None:
            self.language_map = language_map
        self.source_lang = source_lang
        self.source_lang_english = self._get_english_lang(source_lang)
        self.ocr_key = ocr_model

    def _get_english_lang(self, translated_lang: str) -> str:
        return self.language_map.get(translated_lang, translated_lang)

    def process(self, img: np.ndarray, blk_list: list[TextBlock]) -> list[TextBlock]:
        """Recognize text in the supplied blocks."""
        self._set_source_language(blk_list)

        if self.source_lang_english == "Auto":
            return self._process_auto(img, blk_list)

        engine = OCRFactory.create_engine(self.source_lang_english, self.ocr_key)
        return self._dispatch_with_override(img, blk_list, engine)

    def _process_auto(self, img: np.ndarray, blk_list: list[TextBlock]) -> list[TextBlock]:
        """Route each block using block script plus a page-level fallback."""
        dominant_script = self._get_dominant_page_script(blk_list)
        groups: dict[str, list[TextBlock]] = {}
        for blk in blk_list:
            resolved_script = self._resolve_auto_script(blk, dominant_script)
            bucket = get_ocr_bucket_for_script(resolved_script)
            groups.setdefault(bucket, []).append(blk)

        for bucket, blks in groups.items():
            engine = OCRFactory.create_engine(bucket, self.ocr_key)
            self._dispatch_with_override(img, blks, engine)

        return blk_list

    def _set_source_language(self, blk_list: list[TextBlock]) -> None:
        if self.source_lang_english == "Auto":
            dominant_script = self._get_dominant_page_script(blk_list)
            for blk in blk_list:
                resolved_script = self._resolve_auto_script(blk, dominant_script)
                blk.source_lang = get_lang_code_for_script(resolved_script)
            return

        source_lang_code = language_codes.get(self.source_lang_english, "en")
        for blk in blk_list:
            blk.source_lang = source_lang_code

    def _dispatch_with_override(self, img: np.ndarray, blk_list: list[TextBlock], engine) -> list[TextBlock]:
        if type(engine).__name__ not in _MANGA_OCR_CLASS_NAMES:
            return engine.process_image(img, blk_list)

        h, w = img.shape[:2]
        override = []
        normal = []
        for blk in blk_list:
            if _should_override_to_ppocr(blk, w, h):
                override.append(blk)
            else:
                normal.append(blk)

        if override:
            ppocr_engine = OCRFactory._create_ppocr("ja")
            ppocr_engine.process_image(img, override)
        if normal:
            engine.process_image(img, normal)

        return blk_list

    def _resolve_auto_script(self, blk: TextBlock, dominant_script: str) -> str:
        script = normalize_script(getattr(blk, "script", ""))
        if is_supported_script(script):
            return script
        return dominant_script or script

    def _get_dominant_page_script(self, blk_list: list[TextBlock]) -> str:
        return get_dominant_page_script(blk_list)

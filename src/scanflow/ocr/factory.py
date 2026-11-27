"""Factory for local OCR engines (PPOCRv5 ONNX and MangaOCR mobile ONNX)."""

from .base import OCREngine
from .ppocr import PPOCRv5Engine
from .manga_ocr.mobile import MangaOCRMobileONNXEngine


class OCRFactory:
    """Factory for creating appropriate OCR engines."""

    _engines = {}  # Cache of created engines
    _DEFAULT_BACKEND = "onnx"

    @classmethod
    def create_engine(
        cls,
        source_lang_english: str = "English",
        ocr_model: str = "Default",
        backend: str | None = None,
    ) -> OCREngine:
        """Create or retrieve a CPU-only local OCR engine."""
        effective_backend = cls._resolve_backend(backend)
        cache_key = f"{ocr_model}_{source_lang_english}_{effective_backend}"

        if cache_key in cls._engines:
            return cls._engines[cache_key]

        engine = cls._create_new_engine(
            source_lang_english, ocr_model, effective_backend
        )
        cls._engines[cache_key] = engine
        return engine

    @classmethod
    def release_all(cls) -> None:
        """Close cached OCR ONNX engines after a request so no model stays resident."""
        engines = list(cls._engines.values())
        cls._engines.clear()
        for engine in engines:
            close = getattr(engine, "close", None)
            if callable(close):
                close()

    @classmethod
    def _resolve_backend(cls, backend: str | None = None) -> str:
        # Cloud and third-party OCR engines are not part of the server.
        return cls._DEFAULT_BACKEND

    @classmethod
    def _create_new_engine(
        cls,
        source_lang_english: str = "English",
        ocr_model: str = "Default",
        backend: str | None = None,
    ) -> OCREngine:
        """Create a new OCR engine instance based on language."""
        effective_backend = cls._resolve_backend(backend)

        make_japanese = lambda: cls._create_manga_ocr(effective_backend)
        make_korean = lambda: cls._create_ppocr("ko", effective_backend)
        make_chinese = lambda: cls._create_ppocr("ch", effective_backend)
        make_cyrillic = lambda: cls._create_ppocr("ru", effective_backend)
        make_latin = lambda: cls._create_ppocr("latin", effective_backend)
        make_english = lambda: cls._create_ppocr("en", effective_backend)
        # PPOCR-ja is used only for large Japanese Free text; ordinary Japanese
        # Text blocks go through MangaOCR mobile ONNX.
        make_ppocr_ja = lambda: cls._create_ppocr("ja", effective_backend)

        # Script buckets (also used directly when the source language is Auto).
        script_factories = {
            "latin": make_latin,
            "cyrillic": make_cyrillic,
            "japanese": make_japanese,
            "korean": make_korean,
            "chinese": make_chinese,
        }

        language_to_bucket = {
            "Japanese": "japanese",
            "Korean": "korean",
            "Chinese": "chinese",
            "Russian": "cyrillic",
            "French": "latin",
            "Spanish": "latin",
            "Italian": "latin",
            "German": "latin",
            "Dutch": "latin",
        }

        language_factories = {
            **script_factories,
            **{
                lang: script_factories[bucket]
                for lang, bucket in language_to_bucket.items()
            },
            "English": make_english,
            "en": make_english,
            "zh": make_chinese,
            "ja": make_ppocr_ja,
        }

        factory = language_factories.get(source_lang_english)
        if factory is not None:
            return factory()
        # Unknown/Auto languages fall back to the English recognition model.
        return make_english()

    @staticmethod
    def _create_manga_ocr(backend: str = "onnx") -> OCREngine:
        engine = MangaOCRMobileONNXEngine()
        engine.initialize(device="cpu")
        return engine

    @staticmethod
    def _create_ppocr(lang: str = "ch", backend: str = "onnx") -> OCREngine:
        engine = PPOCRv5Engine()
        engine.initialize(lang=lang, device="cpu", use_text_lines=True)
        return engine

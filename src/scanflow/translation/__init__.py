"""Provider-agnostic translation seam."""

from .factory import load_translator
from .openai_adapter import OpenAICompatibleTranslator
from .protocol import TranslationError, Translator
from .stub import StubTranslator

__all__ = [
    "TranslationError",
    "Translator",
    "OpenAICompatibleTranslator",
    "StubTranslator",
    "load_translator",
]

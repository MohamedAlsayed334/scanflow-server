from __future__ import annotations

import importlib

from ..config import Config
from .protocol import TranslationError, Translator


def _resolve(import_path: str) -> object:
    module_name, separator, attribute = import_path.rpartition(".")
    if not separator:
        raise TranslationError(f"invalid provider path: {import_path!r}")
    try:
        module = importlib.import_module(module_name)
    except Exception as exc:
        raise TranslationError(
            f"cannot import provider module: {module_name!r}"
        ) from exc
    try:
        return getattr(module, attribute)
    except AttributeError as exc:
        raise TranslationError(f"provider not found: {import_path!r}") from exc


def load_translator(config: Config) -> Translator:
    """Create the configured provider without hard-coding vendor code in the app."""
    provider = _resolve(config.translator_provider)
    if not isinstance(provider, type) and isinstance(provider, Translator):
        return provider

    try:
        instance = provider(config)
    except TranslationError:
        raise
    except Exception as exc:
        raise TranslationError(
            f"cannot create provider: {config.translator_provider!r}"
        ) from exc

    if not isinstance(instance, Translator):
        raise TranslationError(
            f"provider does not implement Translator: {config.translator_provider!r}"
        )
    return instance

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable


class TranslationError(RuntimeError):
    """Raised when a provider cannot translate the supplied texts."""


@runtime_checkable
class Translator(Protocol):
    """Translates source texts into one target language, preserving order."""

    def translate(
        self,
        texts: Sequence[str],
        *,
        source_lang: str | None,
        target_lang: str,
        extra_context: str | None = None,
    ) -> list[str]:
        """Return one translated string for every input string."""
        ...

    def is_configured(self) -> bool:
        """Report whether this provider has everything it needs to translate."""
        ...

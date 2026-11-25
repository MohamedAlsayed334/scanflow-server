from __future__ import annotations

from collections.abc import Sequence

from ..config import Config


class StubTranslator:
    """Deterministic provider used by tests; never contacts a network."""

    def __init__(self, config: Config | None = None) -> None:
        self._config = config

    def translate(
        self,
        texts: Sequence[str],
        *,
        source_lang: str | None,
        target_lang: str,
        extra_context: str | None = None,
    ) -> list[str]:
        return [f"[{target_lang}] {text}" for text in texts]

    def is_configured(self) -> bool:
        return True

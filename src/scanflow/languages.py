"""Canonical language sets for the Page translation contracts."""

from __future__ import annotations

SUPPORTED_SOURCE_LANGS = frozenset({"en", "zh", "ja"})
SUPPORTED_TARGET_LANGS = frozenset({"en", "ar"})

V2_SUPPORTED_SOURCE_LANGS = frozenset({"en", "zh", "ja", "ko", "ru", "fr", "de", "es"})
V2_SUPPORTED_TARGET_LANGS = frozenset({"en", "ar", "zh", "ja", "ko", "ru", "fr", "de", "es"})

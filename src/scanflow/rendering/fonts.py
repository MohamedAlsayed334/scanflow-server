"""Auto-installed and selectable Qt fonts for Page translation rendering."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtGui import QFontDatabase

from ..utils.download_file import download_url_to_file
from ..utils.paths import get_model_path

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FontSpec:
    """Downloadable font definition cached under ``$MODEL_DIR/fonts``."""

    family: str
    filename: str
    url: str
    scripts: tuple[str, ...]


FONT_CATALOG: dict[str, FontSpec] = {
    "Noto Sans": FontSpec(
        family="Noto Sans",
        filename="NotoSans.ttf",
        url="https://github.com/google/fonts/raw/main/ofl/notosans/NotoSans%5Bwdth%2Cwght%5D.ttf",
        scripts=("en", "fr", "de", "es", "ru"),
    ),
    "Noto Naskh Arabic": FontSpec(
        family="Noto Naskh Arabic",
        filename="NotoNaskhArabic.ttf",
        url=(
            "https://github.com/google/fonts/raw/main/ofl/notonaskharabic/"
            "NotoNaskhArabic%5Bwght%5D.ttf"
        ),
        scripts=("ar",),
    ),
    "Noto Kufi Arabic": FontSpec(
        family="Noto Kufi Arabic",
        filename="NotoKufiArabic.ttf",
        url=(
            "https://github.com/google/fonts/raw/main/ofl/notokufiarabic/"
            "NotoKufiArabic%5Bwght%5D.ttf"
        ),
        scripts=("ar",),
    ),
    "Cairo": FontSpec(
        family="Cairo",
        filename="Cairo.ttf",
        url="https://github.com/google/fonts/raw/main/ofl/cairo/Cairo%5Bslnt%2Cwght%5D.ttf",
        scripts=("ar", "en"),
    ),
    "Amiri": FontSpec(
        family="Amiri",
        filename="Amiri-Regular.ttf",
        url="https://github.com/google/fonts/raw/main/ofl/amiri/Amiri-Regular.ttf",
        scripts=("ar",),
    ),
}

_FONT_CATALOG_LOWER: dict[str, FontSpec] = {
    name.lower(): spec for name, spec in FONT_CATALOG.items()
}

DEFAULT_FONTS_BY_TARGET: dict[str, tuple[str, ...]] = {
    "ar": ("Noto Naskh Arabic",),
    "en": ("Noto Sans",),
    "fr": ("Noto Sans",),
    "de": ("Noto Sans",),
    "es": ("Noto Sans",),
    "ru": ("Noto Sans",),
    "zh": (
        "Noto Sans CJK SC",
        "Noto Sans CJK JP",
        "Noto Serif CJK SC",
        "WenQuanYi Micro Hei",
    ),
    "ja": (
        "Noto Sans CJK JP",
        "Noto Sans CJK SC",
        "Noto Serif CJK JP",
        "WenQuanYi Micro Hei",
    ),
    "ko": (
        "Noto Sans CJK KR",
        "Noto Sans CJK SC",
        "WenQuanYi Micro Hei",
    ),
}

_REGISTERED_PATHS: set[Path] = set()


def _register_font_file(path: Path) -> list[str]:
    resolved = path.resolve()
    font_id = QFontDatabase.addApplicationFont(str(resolved))
    if font_id < 0:
        logger.warning("Qt could not register font file %s", resolved)
        return []
    _REGISTERED_PATHS.add(resolved)
    return list(QFontDatabase.applicationFontFamilies(font_id))


def _ensure_cached_font(spec: FontSpec, *, download: bool) -> str | None:
    dest = get_model_path("fonts", spec.filename)
    if not dest.exists():
        if not download:
            return None
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            logger.info("Downloading font %s to %s", spec.family, dest)
            download_url_to_file(spec.url, str(dest), hash_prefix=None, progress=False)
        except Exception as exc:
            logger.warning("Could not download font %s: %s", spec.family, exc)
            return None
    families = _register_font_file(dest)
    return families[0] if families else None


def register_cached_fonts() -> list[str]:
    """Register any already-downloaded preset fonts under ``$MODEL_DIR/fonts``."""
    loaded: list[str] = []
    for spec in FONT_CATALOG.values():
        path = get_model_path("fonts", spec.filename)
        if path.exists():
            loaded.extend(_register_font_file(path))
    return loaded


def resolve_font_family(
    layout_code: str,
    requested: str = "",
    *,
    auto_install: bool = False,
) -> str:
    """Resolve (and optionally auto-download/register) a Qt font family."""
    clean = (requested or "").strip()
    explicit = clean if clean and clean.lower() != "auto" else ""
    candidates: tuple[str, ...] = (
        (explicit,) if explicit else DEFAULT_FONTS_BY_TARGET.get(layout_code, ())
    )

    installed = set(QFontDatabase.families())
    installed_lower = {name.lower(): name for name in installed}

    for candidate in candidates:
        if candidate in installed:
            return candidate
        matched = installed_lower.get(candidate.lower())
        if matched:
            return matched

    # Try registering an already-cached or freshly downloaded preset font.
    for candidate in candidates:
        spec = _FONT_CATALOG_LOWER.get(candidate.lower())
        if spec is None:
            continue
        loaded = _ensure_cached_font(spec, download=auto_install)
        if loaded:
            return loaded

    return explicit


def list_font_presets() -> list[dict[str, object]]:
    """Describe built-in font presets and whether they are cached locally."""
    items: list[dict[str, object]] = []
    for spec in FONT_CATALOG.values():
        cached = get_model_path("fonts", spec.filename).exists()
        items.append(
            {
                "family": spec.family,
                "scripts": list(spec.scripts),
                "cached": cached,
                "auto_installable": True,
            }
        )
    return items

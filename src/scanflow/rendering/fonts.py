"""Auto-installed and selectable Qt fonts for Page translation rendering."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from PIL import ImageFont
from PySide6.QtGui import QFontDatabase

from ..utils.download_file import download_url_to_file
from ..utils.paths import get_model_path

logger = logging.getLogger(__name__)

_ALLOWED_FONT_EXTS = frozenset({".ttf", ".otf"})
_MAX_FONT_BYTES = 25 * 1024 * 1024
_SAFE_FONT_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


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
    loaded.extend(register_custom_fonts())
    return loaded


def _custom_fonts_dir(model_dir: Path | None = None) -> Path:
    if model_dir is not None:
        return model_dir / "fonts" / "custom"
    return get_model_path("fonts", "custom")


def register_custom_fonts(model_dir: Path | None = None) -> list[str]:
    """Register any user-uploaded ``.ttf``/``.otf`` fonts under ``$MODEL_DIR/fonts/custom``."""
    custom_dir = _custom_fonts_dir(model_dir)
    if not custom_dir.is_dir():
        return []
    loaded: list[str] = []
    for path in sorted(custom_dir.iterdir()):
        if not path.is_file() or path.suffix.lower() not in _ALLOWED_FONT_EXTS:
            continue
        resolved = path.resolve()
        if resolved in _REGISTERED_PATHS:
            continue
        loaded.extend(_register_font_file(resolved))
    return loaded


def install_custom_font_bytes(
    filename: str, data: bytes, *, model_dir: Path | None = None
) -> tuple[str, str]:
    """Validate and save an uploaded ``.ttf``/``.otf`` font into ``$MODEL_DIR/fonts/custom``.

    Returns ``(font_family_name, saved_filename)``.
    """
    if not data or len(data) > _MAX_FONT_BYTES:
        raise ValueError("font file is empty or exceeds 25 MiB limit")
    ext = Path(filename or "").suffix.lower()
    if ext not in _ALLOWED_FONT_EXTS:
        raise ValueError("only .ttf and .otf font files are supported")

    try:
        pil_font = ImageFont.truetype(BytesIO(data), 20)
        family_name, _style = pil_font.getname()
    except Exception as exc:
        raise ValueError("uploaded file is not a valid TrueType/OpenType font") from exc

    clean_stem = _SAFE_FONT_NAME_RE.sub("_", Path(filename).stem).strip("._") or "custom_font"
    custom_dir = _custom_fonts_dir(model_dir)
    custom_dir.mkdir(parents=True, exist_ok=True)
    target_name = f"{clean_stem}{ext}"
    target_path = custom_dir / target_name
    counter = 2
    while target_path.exists():
        target_name = f"{clean_stem}_{counter}{ext}"
        target_path = custom_dir / target_name
        counter += 1

    target_path.write_bytes(data)
    resolved_family = (family_name or "").strip() or clean_stem
    return resolved_family, target_name


def delete_custom_font_file(saved_filename: str, *, model_dir: Path | None = None) -> None:
    """Delete a previously uploaded custom font file if present."""
    if not saved_filename:
        return
    custom_dir = _custom_fonts_dir(model_dir).resolve()
    target = (custom_dir / saved_filename).resolve()
    if custom_dir in target.parents and target.is_file():
        _REGISTERED_PATHS.discard(target)
        target.unlink()


def render_font_preview_png(
    font_family: str,
    sample_text: str = "",
    *,
    target_lang: str = "ar",
    model_dir: Path | None = None,
) -> bytes:
    """Render a compact PNG preview banner for a preset or custom font."""
    import numpy as np

    from .compositor import render_translation, use_custom_fonts_model_dir
    from scanflow.utils.textblock import TextBlock

    text = (sample_text or "").strip() or (
        "مرحبا! هذا نص تجريبي لفقاعة المانغا"
        if target_lang == "ar"
        else "Hello! Speech bubble font preview 123"
    )
    page = np.full((120, 480, 3), 255, dtype=np.uint8)
    block = TextBlock(
        text_bbox=np.array([16, 14, 464, 106], dtype=np.float32),
        text=text,
        translation=text,
    )
    with use_custom_fonts_model_dir(model_dir):
        rendered = render_translation(
            page,
            [block],
            target_lang=target_lang,
            allow_v2_targets=True,
            font_family=font_family,
            auto_install_fonts=True,
            max_font_size=34,
            min_font_size=12,
        )
    return rendered.png_bytes


def resolve_font_family(
    layout_code: str,
    requested: str = "",
    *,
    auto_install: bool = False,
) -> str:
    """Resolve (and optionally auto-download/register) a Qt font family."""
    register_custom_fonts()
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

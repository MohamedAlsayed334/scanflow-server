"""Composite translated Text blocks onto a cleaned Page in offscreen Qt."""

from __future__ import annotations

import io
import os
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Sequence

import numpy as np
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFontDatabase
from PySide6.QtWidgets import QApplication

from .render import (
    get_best_render_area,
    is_vertical_block,
    wrap_blocks_for_rendering,
)
from .save_renderer import ImageSaveRenderer
from .text.text_item_properties import TextItemProperties
from .text_item import OutlineInfo, OutlineType
from scanflow.languages import SUPPORTED_TARGET_LANGS, V2_SUPPORTED_TARGET_LANGS
from scanflow.utils.language_utils import get_language_code

if TYPE_CHECKING:
    from scanflow.utils.textblock import TextBlock


_LAYOUT_TARGET_NAMES = {
    "en": "English",
    "ar": "Arabic",
    "zh": "Chinese",
    "ja": "Japanese",
    "ko": "Korean",
    "ru": "Russian",
    "fr": "French",
    "de": "German",
    "es": "Spanish",
}
_PREFERRED_FONTS = {
    "ar": ("Noto Naskh Arabic",),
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

# Internal test hook: isolated vertical-CJK layout tests force ``zh`` without
# adding it to the public request API.  Never set this from request handling.
_forced_layout_target: ContextVar[str | None] = ContextVar("forced_layout_target", default=None)


@dataclass(frozen=True)
class RenderedTextBlock:
    """Observable layout of one Text block painted onto the Page."""

    text: str
    font_size: float
    xyxy: tuple[int, int, int, int]
    rotation: float
    vertical: bool
    direction: Qt.LayoutDirection


@dataclass(frozen=True)
class RenderedPage:
    """RGB PNG bytes for the Page and the Text blocks actually rendered."""

    png_bytes: bytes
    text_blocks: tuple[RenderedTextBlock, ...] = ()

    @property
    def text_block_count(self) -> int:
        return len(self.text_blocks)


def _ensure_qapplication() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def _validate_page(page_rgb: np.ndarray) -> np.ndarray:
    page = np.asarray(page_rgb)
    if page.ndim != 3 or page.shape[2] != 3:
        raise ValueError("Page must be an RGB image")
    if page.dtype != np.uint8:
        page = page.astype(np.uint8)
    return np.ascontiguousarray(page)


def _effective_layout_target(target_lang: str) -> str:
    return _forced_layout_target.get() or target_lang


@contextmanager
def _force_zh_layout_for_tests():
    """Force the internal ``zh`` layout target for isolated layout tests only.

    The public request API still accepts only ``en``/``ar``; this hook never
    changes the public target language, only how Text blocks are wrapped.
    """
    token = _forced_layout_target.set("zh")
    try:
        yield
    finally:
        _forced_layout_target.reset(token)


def _qcolor(value, default: str) -> QColor:
    if isinstance(value, QColor):
        color = QColor(value)
    elif isinstance(value, (tuple, list)) and len(value) >= 3:
        color = QColor(*(int(channel) for channel in value[:3]))
    elif isinstance(value, str) and value:
        color = QColor(value)
    else:
        color = QColor()
    return color if color.isValid() else QColor(default)


def _optional_qcolor(value, default: str | None) -> QColor | None:
    if value is None and default is None:
        return None
    color = _qcolor(value if value is not None else default, default or "#000000")
    return color if color.isValid() else None


def _font_family_for_target(layout_code: str, requested: str) -> str:
    if requested.strip():
        return requested
    installed = set(QFontDatabase.families())
    for family in _PREFERRED_FONTS.get(layout_code, ()):
        if family in installed:
            return family
    return ""


def _clamp_xyxy(xyxy, page: np.ndarray) -> tuple[int, int, int, int] | None:
    height, width = page.shape[:2]
    x1, y1, x2, y2 = (int(round(float(value))) for value in xyxy)
    x1, x2 = max(0, x1), min(width, x2)
    y1, y2 = max(0, y1), min(height, y2)
    if x2 <= x1 or y2 <= y1:
        return None
    return x1, y1, x2, y2


def _renderable_blocks(text_blocks: Sequence["TextBlock"]) -> list["TextBlock"]:
    copied = []
    for block in text_blocks:
        translation = getattr(block, "translation", "")
        if not translation or not translation.strip():
            continue
        block_copy = block.deep_copy()
        block_copy.xyxy = np.asarray(block_copy.xyxy, dtype=np.int32).copy()
        if block_copy.bubble_xyxy is not None:
            block_copy.bubble_xyxy = np.asarray(block_copy.bubble_xyxy, dtype=np.int32).copy()
        copied.append(block_copy)
    return copied


def render_translation(
    page_rgb: np.ndarray,
    text_blocks: Sequence["TextBlock"],
    *,
    target_lang: str,
    allow_v2_targets: bool = False,
    font_family: str = "",
    outline_color: str | None = "#FFFFFF",
    outline_width: float = 1.0,
    max_font_size: int = 40,
    min_font_size: int = 10,
    line_spacing: float = 1.2,
) -> RenderedPage:
    """Render translations into the Page and encode the result as RGB PNG.

    Text styling is fixed by the service: only the layout controls needed by
    the contract (wrapping, fitting, outlines, rotation, RTL and vertical CJK)
    are exposed. Per-Text-block color, weight and alignment are ignored.
    """
    allowed_targets = V2_SUPPORTED_TARGET_LANGS if allow_v2_targets else SUPPORTED_TARGET_LANGS
    if target_lang not in allowed_targets:
        raise ValueError(f"Unsupported target language: {target_lang}")
    layout_code = _effective_layout_target(target_lang)
    layout_target = _LAYOUT_TARGET_NAMES[layout_code]
    direction = (
        Qt.LayoutDirection.RightToLeft if layout_code == "ar" else Qt.LayoutDirection.LeftToRight
    )
    _ensure_qapplication()
    font_family = _font_family_for_target(layout_code, font_family)

    page = _validate_page(page_rgb)
    prepared = _renderable_blocks(text_blocks)
    get_best_render_area(prepared, page)

    renderer = ImageSaveRenderer(page)
    rendered: list[RenderedTextBlock] = []
    alignment = Qt.AlignmentFlag.AlignCenter

    try:
        for block in prepared:
            x1, y1, width, height = (int(value) for value in block.xywh)
            box = _clamp_xyxy((x1, y1, x1 + width, y1 + height), page)
            if box is None:
                continue
            x1, y1, x2, y2 = box
            width, height = x2 - x1, y2 - y1

            wrapped = wrap_blocks_for_rendering(
                [block],
                layout_target,
                font_family=font_family,
                line_spacing=line_spacing or 1.2,
                outline_width=outline_width,
                alignment=alignment,
                direction=direction,
                init_font_size=max_font_size or 40,
                min_font_size=min_font_size or 10,
            )[0]
            vertical = is_vertical_block(block, get_language_code(layout_target))

            stroke_color = _optional_qcolor(outline_color, None)
            outlines = []
            if stroke_color is not None and outline_width > 0:
                outlines.append(
                    OutlineInfo(
                        start=0,
                        end=max(0, len(wrapped.text) - 1),
                        color=stroke_color,
                        width=float(outline_width),
                        type=OutlineType.Full_Document,
                    )
                )

            props = TextItemProperties(
                text=wrapped.text,
                font_family=font_family,
                font_size=wrapped.font_size,
                text_color=QColor("#000000"),
                alignment=alignment,
                line_spacing=line_spacing or 1.2,
                outline_color=stroke_color,
                outline_width=float(outline_width),
                outline=bool(outlines),
                bold=False,
                italic=False,
                underline=False,
                direction=direction,
                position=(x1, y1),
                rotation=float(getattr(block, "angle", 0) or 0),
                scale=1.0,
                transform_origin=(width / 2, height / 2),
                width=float(width),
                height=float(height),
                vertical=vertical,
                selection_outlines=outlines,
            )
            renderer.add_state_to_image({"text_items_state": [props.to_dict()]})
            rendered.append(
                RenderedTextBlock(
                    text=wrapped.text,
                    font_size=wrapped.font_size,
                    xyxy=(x1, y1, x2, y2),
                    rotation=props.rotation,
                    vertical=vertical,
                    direction=direction,
                )
            )

        final_rgb = renderer.render_to_image()
    finally:
        close = getattr(renderer, "close", None)
        if callable(close):
            close()

    buffer = io.BytesIO()
    Image.fromarray(final_rgb, mode="RGB").save(buffer, format="PNG")
    return RenderedPage(png_bytes=buffer.getvalue(), text_blocks=tuple(rendered))

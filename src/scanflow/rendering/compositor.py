"""Composite translated Text blocks onto a cleaned Page in offscreen Qt."""

from __future__ import annotations

import atexit
import io
import os
import subprocess
import sys
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Sequence

import numpy as np
from PIL import Image
from PySide6.QtCore import Qt, QThread
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication

from .fonts import DEFAULT_FONTS_BY_TARGET, register_custom_fonts, resolve_font_family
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
_PREFERRED_FONTS = DEFAULT_FONTS_BY_TARGET

# Internal test hook: isolated vertical-CJK layout tests force ``zh`` without
# adding it to the public request API.  Never set this from request handling.
_forced_layout_target: ContextVar[str | None] = ContextVar("forced_layout_target", default=None)
_custom_fonts_model_dir: ContextVar[str | None] = ContextVar("custom_fonts_model_dir", default=None)


@contextmanager
def use_custom_fonts_model_dir(model_dir: Path | None):
    """Propagate a custom ``model_dir`` to Qt main-thread / subprocess rendering."""
    token = _custom_fonts_model_dir.set(str(model_dir) if model_dir is not None else None)
    try:
        yield
    finally:
        _custom_fonts_model_dir.reset(token)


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
    font_family: str = ""

    @property
    def text_block_count(self) -> int:
        return len(self.text_blocks)


def _ensure_qapplication() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


class _PersistentRenderWorker:
    """Single long-lived subprocess that keeps QApplication on its main thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        atexit.register(self.close)

    def _ensure_started(self) -> subprocess.Popen[bytes]:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        self.close()
        env = os.environ.copy()
        env.setdefault("QT_QPA_PLATFORM", "offscreen")
        self._proc = subprocess.Popen(
            [sys.executable, "-m", "scanflow.rendering.render_cli", "--worker"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            env=env,
        )
        return self._proc

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=1.5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def render(self, header: dict, payload: bytes) -> tuple[dict, bytes]:
        from .render_cli import read_frame, write_frame

        with self._lock:
            last_exc: Exception | None = None
            for _attempt in range(2):
                proc = self._ensure_started()
                assert proc.stdin is not None and proc.stdout is not None
                try:
                    write_frame(proc.stdin, header, payload)
                    response = read_frame(proc.stdout)
                    if response is None:
                        raise EOFError("render worker exited unexpectedly")
                    return response
                except (BrokenPipeError, EOFError, OSError) as exc:
                    last_exc = exc
                    self.close()
            raise RuntimeError("render worker failed") from last_exc


_RENDER_WORKER = _PersistentRenderWorker()


def _should_use_render_subprocess() -> bool:
    """Return True when the current thread cannot safely own Qt GUI rendering."""
    if threading.current_thread() is not threading.main_thread():
        return True
    app = QApplication.instance()
    return app is not None and app.thread() != QThread.currentThread()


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


def _resolve_block_colors(
    block: "TextBlock",
    outline_color: str | None,
    *,
    auto_text_color: bool,
) -> tuple[QColor, QColor | None]:
    """Pick text & contrasting outline colors for a TextBlock."""
    stroke_color = _optional_qcolor(outline_color, None)
    if not auto_text_color:
        return QColor("#000000"), stroke_color

    detected = getattr(block, "font_color", None)
    if not detected:
        return QColor("#000000"), stroke_color

    text_color = _qcolor(detected, "#000000")
    luma = (
        0.299 * text_color.red()
        + 0.587 * text_color.green()
        + 0.114 * text_color.blue()
    )
    if stroke_color is not None and luma >= 145.0:
        # Flip default white outline to dark outline for light/white bubble text.
        if stroke_color.name().lower() == "#ffffff":
            stroke_color = QColor("#000000")
    return text_color, stroke_color


def _font_family_for_target(layout_code: str, requested: str, *, auto_install: bool = False) -> str:
    return resolve_font_family(layout_code, requested, auto_install=auto_install)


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
    auto_install_fonts: bool = False,
    auto_text_color: bool = False,
    outline_color: str | None = "#FFFFFF",
    outline_width: float = 1.0,
    max_font_size: int = 40,
    min_font_size: int = 10,
    line_spacing: float = 1.2,
) -> RenderedPage:
    """Render translations into the Page and encode the result as RGB PNG.

    Text styling defaults to black with a white outline unless
    ``auto_text_color=True`` enables per-block foreground colors detected from
    the source Page (with contrasting dark outlines for light text).
    """
    allowed_targets = V2_SUPPORTED_TARGET_LANGS if allow_v2_targets else SUPPORTED_TARGET_LANGS
    if target_lang not in allowed_targets:
        raise ValueError(f"Unsupported target language: {target_lang}")

    page = _validate_page(page_rgb)
    if _should_use_render_subprocess():
        return _render_translation_via_worker(
            page,
            text_blocks,
            target_lang=target_lang,
            allow_v2_targets=allow_v2_targets,
            font_family=font_family,
            auto_install_fonts=auto_install_fonts,
            auto_text_color=auto_text_color,
            outline_color=outline_color,
            outline_width=outline_width,
            max_font_size=max_font_size,
            min_font_size=min_font_size,
            line_spacing=line_spacing,
        )

    return _render_translation_in_process(
        page,
        text_blocks,
        target_lang=target_lang,
        allow_v2_targets=allow_v2_targets,
        font_family=font_family,
        auto_install_fonts=auto_install_fonts,
        auto_text_color=auto_text_color,
        outline_color=outline_color,
        outline_width=outline_width,
        max_font_size=max_font_size,
        min_font_size=min_font_size,
        line_spacing=line_spacing,
    )


def _render_translation_via_worker(
    page: np.ndarray,
    text_blocks: Sequence["TextBlock"],
    *,
    target_lang: str,
    allow_v2_targets: bool,
    font_family: str,
    auto_install_fonts: bool,
    auto_text_color: bool,
    outline_color: str | None,
    outline_width: float,
    max_font_size: int,
    min_font_size: int,
    line_spacing: float,
) -> RenderedPage:
    from .render_cli import serialize_block

    header = {
        "shape": list(page.shape),
        "blocks": [serialize_block(block) for block in text_blocks],
        "forced_layout_target": _forced_layout_target.get(),
        "custom_fonts_model_dir": _custom_fonts_model_dir.get(),
        "kwargs": {
            "target_lang": target_lang,
            "allow_v2_targets": allow_v2_targets,
            "font_family": font_family,
            "auto_install_fonts": auto_install_fonts,
            "auto_text_color": auto_text_color,
            "outline_color": outline_color,
            "outline_width": outline_width,
            "max_font_size": max_font_size,
            "min_font_size": min_font_size,
            "line_spacing": line_spacing,
        },
    }
    resp_header, png_bytes = _RENDER_WORKER.render(header, page.tobytes())
    if not resp_header.get("ok"):
        error_type = resp_header.get("error_type", "RuntimeError")
        message = resp_header.get("error", "render worker failed")
        if error_type == "ValueError":
            raise ValueError(message)
        raise RuntimeError(f"{error_type}: {message}")

    blocks = tuple(
        RenderedTextBlock(
            text=item["text"],
            font_size=float(item["font_size"]),
            xyxy=tuple(int(v) for v in item["xyxy"]),
            rotation=float(item["rotation"]),
            vertical=bool(item["vertical"]),
            direction=Qt.LayoutDirection(int(item["direction"])),
        )
        for item in resp_header.get("text_blocks", [])
    )
    return RenderedPage(
        png_bytes=png_bytes,
        text_blocks=blocks,
        font_family=str(resp_header.get("font_family", "")),
    )


def _render_translation_in_process(
    page: np.ndarray,
    text_blocks: Sequence["TextBlock"],
    *,
    target_lang: str,
    allow_v2_targets: bool = False,
    font_family: str = "",
    auto_install_fonts: bool = False,
    auto_text_color: bool = False,
    outline_color: str | None = "#FFFFFF",
    outline_width: float = 1.0,
    max_font_size: int = 40,
    min_font_size: int = 10,
    line_spacing: float = 1.2,
) -> RenderedPage:
    allowed_targets = V2_SUPPORTED_TARGET_LANGS if allow_v2_targets else SUPPORTED_TARGET_LANGS
    if target_lang not in allowed_targets:
        raise ValueError(f"Unsupported target language: {target_lang}")
    layout_code = _effective_layout_target(target_lang)
    layout_target = _LAYOUT_TARGET_NAMES[layout_code]
    direction = (
        Qt.LayoutDirection.RightToLeft if layout_code == "ar" else Qt.LayoutDirection.LeftToRight
    )
    _ensure_qapplication()
    custom_dir = _custom_fonts_model_dir.get()
    if custom_dir:
        register_custom_fonts(Path(custom_dir))
    font_family = _font_family_for_target(layout_code, font_family, auto_install=auto_install_fonts)

    page = _validate_page(page)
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

            text_color, stroke_color = _resolve_block_colors(
                block, outline_color, auto_text_color=auto_text_color
            )
            outlines = []
            if stroke_color is not None and outline_width > 0:
                outlines.append(
                    OutlineInfo(
                        start=0,
                        end=len(wrapped.text),
                        color=stroke_color,
                        width=float(outline_width),
                        type=OutlineType.Full_Document,
                    )
                )

            rendered_h = float(wrapped.rendered_height or height)
            y_offset = max(0.0, (height - rendered_h) / 2.0) if not vertical else 0.0
            item_height = float(max(1.0, min(float(height), rendered_h))) if not vertical else float(height)

            props = TextItemProperties(
                text=wrapped.text,
                font_family=font_family,
                font_size=wrapped.font_size,
                text_color=text_color,
                alignment=alignment,
                line_spacing=line_spacing or 1.2,
                outline_color=stroke_color,
                outline_width=float(outline_width),
                outline=bool(outlines),
                bold=False,
                italic=False,
                underline=False,
                direction=direction,
                position=(float(x1), float(y1) + y_offset),
                rotation=float(getattr(block, "angle", 0) or 0),
                scale=1.0,
                transform_origin=(width / 2, item_height / 2),
                width=float(width),
                height=item_height,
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
    return RenderedPage(
        png_bytes=buffer.getvalue(),
        text_blocks=tuple(rendered),
        font_family=font_family,
    )

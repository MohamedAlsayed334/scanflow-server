"""Erase original text from a Page before translated Text blocks are rendered."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import numpy as np

from ..inpainting.handler import InpaintingHandler
from ..inpainting.schema import Config as InpaintingConfig
from ..inpainting.schema import HDStrategy
from ..utils.image_utils import generate_mask
from ..utils.textblock import TextBlock

# Padding and bubble inset behavior come from the reference generate_mask path.
TEXT_MASK_PADDING = 5

_INPAINTING_CONFIG = InpaintingConfig(hd_strategy=HDStrategy.ORIGINAL)


def _can_erase(block: TextBlock) -> bool:
    """Only Text blocks with OCR text and a translation need erasing."""
    return bool(
        getattr(block, "text", None)
        and block.text.strip()
        and getattr(block, "translation", None)
        and block.translation.strip()
    )


def erase_original_text(
    page: np.ndarray,
    text_blocks: Sequence[TextBlock],
    *,
    inpaint_model: str = "lama",
    session_factory: Callable[..., Any] | None = None,
) -> np.ndarray:
    """Return a Page with the original text of renderable Text blocks erased.

    The selected ONNX inpainter (``aot`` or ``lama``) is created for this stage
    only and released before the cleaned Page is returned. A stub
    ``session_factory`` keeps tests offline.
    """
    blocks = [block for block in text_blocks if _can_erase(block)]
    mask = generate_mask(page, blocks, default_padding=TEXT_MASK_PADDING)
    if not np.any(mask):
        return page.copy()

    handler = InpaintingHandler(
        _INPAINTING_CONFIG,
        model_name=inpaint_model,
        session_factory=session_factory,
    )
    try:
        return handler.manual_inpaint(page, mask, blk_list=blocks)
    finally:
        handler.release()

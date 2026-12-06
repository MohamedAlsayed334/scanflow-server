"""AOT inpainting wrapper (CPU-only ONNX model for low-memory hosts)."""

from __future__ import annotations

import logging

import numpy as np
from PIL import Image

from scanflow import imkit as imk

from ..utils.device import get_providers
from ..utils.download import ModelDownloader, ModelID
from ..utils.inpainting import pad_img_to_modulo
from ..utils.onnx import make_session, make_session_options
from .base import InpaintModel
from .schema import Config

logger = logging.getLogger(__name__)

MODEL_FILENAME = "aot.onnx"


def _make_aot_session_options():
    return make_session_options(log_severity_level=3, low_mem=False)


def _resize_keep_aspect(
    img: np.ndarray,
    target_size: int,
    mode: Image.Resampling = Image.Resampling.BILINEAR,
) -> np.ndarray:
    max_dim = max(img.shape[:2])
    if max_dim <= 0:
        return img
    scale = target_size / float(max_dim)
    new_w = max(1, round(img.shape[1] * scale))
    new_h = max(1, round(img.shape[0] * scale))
    return imk.resize(img, (new_w, new_h), mode=mode)


class AOT(InpaintModel):
    """AOT-GAN manga inpainting via the compact ONNX runtime model."""

    name = "aot"
    pad_mod = 8
    min_size = 128
    max_size = 1024

    def init_model(self, device, *, session=None, session_factory=None, **kwargs):
        self.backend = "onnx"
        if session is not None:
            self.session = session
            return

        providers = get_providers("cpu")
        if session_factory is not None:
            self.session = session_factory(MODEL_FILENAME, providers=providers)
            return

        ModelDownloader.get(ModelID.AOT_ONNX)
        onnx_path = ModelDownloader.primary_path(ModelID.AOT_ONNX)
        self.session = make_session(
            onnx_path,
            sess_options=_make_aot_session_options(),
            providers=providers,
        )

    def close(self) -> None:
        """Release the ONNX session so no model stays resident after a stage."""
        session = getattr(self, "session", None)
        self.session = None
        if session is not None:
            close = getattr(session, "close", None)
            if callable(close):
                close()

    @staticmethod
    def is_downloaded() -> bool:
        return ModelDownloader.is_downloaded(ModelID.AOT_ONNX)

    @staticmethod
    def _ensure_2d_mask(mask: np.ndarray) -> np.ndarray:
        if mask.ndim == 3:
            return mask[:, :, 0]
        return mask

    def forward(self, image: np.ndarray, mask: np.ndarray, config: Config) -> np.ndarray:
        """Inpaint ``image`` (RGB uint8) using ``mask`` (H, W) and return RGB uint8."""
        mask_2d = self._ensure_2d_mask(mask)
        im_h, im_w = image.shape[:2]

        working_image = image
        working_mask = mask_2d
        if max(working_image.shape[:2]) > self.max_size:
            working_image = _resize_keep_aspect(
                working_image, self.max_size, mode=Image.Resampling.BILINEAR
            )
            working_mask = _resize_keep_aspect(
                working_mask, self.max_size, mode=Image.Resampling.NEAREST
            )

        work_h, work_w = working_image.shape[:2]
        if (
            work_h < (self.min_size or 0)
            or work_w < (self.min_size or 0)
            or work_h % self.pad_mod != 0
            or work_w % self.pad_mod != 0
        ):
            working_image = pad_img_to_modulo(
                working_image, mod=self.pad_mod, min_size=self.min_size
            )
            working_mask = self._ensure_2d_mask(
                pad_img_to_modulo(working_mask, mod=self.pad_mod, min_size=self.min_size)
            )

        img_np = (working_image.astype(np.float32) / 127.5) - 1.0
        mask_np = ((working_mask.astype(np.float32) / 255.0) >= 0.5).astype(np.float32)
        img_np = img_np * (1.0 - mask_np[..., np.newaxis])

        img_nchw = np.transpose(img_np, (2, 0, 1))[np.newaxis, ...].astype(np.float32)
        mask_nchw = mask_np[np.newaxis, np.newaxis, ...].astype(np.float32)
        ort_inputs = {
            self.session.get_inputs()[0].name: img_nchw,
            self.session.get_inputs()[1].name: mask_nchw,
        }
        out = self.session.run(None, ort_inputs)[0]
        img_inpainted = (out[0].transpose(1, 2, 0) + 1.0) * 127.5
        img_inpainted = np.clip(np.round(img_inpainted), 0, 255).astype(np.uint8)
        img_inpainted = img_inpainted[:work_h, :work_w, :]

        if img_inpainted.shape[0] != im_h or img_inpainted.shape[1] != im_w:
            img_inpainted = imk.resize(
                img_inpainted,
                (im_w, im_h),
                mode=Image.Resampling.BILINEAR,
            )
        return img_inpainted

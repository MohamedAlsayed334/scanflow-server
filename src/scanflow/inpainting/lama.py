"""LaMa inpainting wrapper (dynamic ONNX model only)."""

import logging

import numpy as np

from ..utils.device import get_providers
from ..utils.download import ModelDownloader, ModelID
from ..utils.inpainting import norm_img
from ..utils.onnx import make_session
from .base import InpaintModel
from .schema import Config

logger = logging.getLogger(__name__)


class LaMa(InpaintModel):
    """LaMa manga inpainting via the dynamic ONNX runtime model."""

    name = "lama"
    pad_mod = 8
    preferred_backend = "onnx"

    def init_model(self, device, **kwargs):
        self.backend = "onnx"
        ModelDownloader.get(ModelID.LAMA_ONNX)
        onnx_path = ModelDownloader.primary_path(ModelID.LAMA_ONNX)
        providers = get_providers(device)
        self.session = make_session(onnx_path, providers=providers)

    @staticmethod
    def is_downloaded() -> bool:
        return ModelDownloader.is_downloaded(ModelID.LAMA_ONNX)

    def forward(self, image, mask, config: Config):
        """Inpaint ``image`` (RGB uint8) using ``mask`` (H, W).

        Returns an RGB uint8 array with the same size as the input.
        """
        image_n = norm_img(image)
        mask_n = norm_img(mask)
        mask_n = (mask_n > 0).astype("float32")
        image_tensor = image_n[np.newaxis, ...]
        mask_tensor = mask_n[np.newaxis, ...]
        ort_inputs = {
            self.session.get_inputs()[0].name: image_tensor,
            self.session.get_inputs()[1].name: mask_tensor,
        }
        inpainted = self.session.run(None, ort_inputs)[0]
        cur_res = inpainted[0].transpose(1, 2, 0)
        cur_res = np.clip(cur_res * 255, 0, 255).astype("uint8")
        return cur_res

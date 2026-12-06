"""LaMa inpainting wrapper (dynamic ONNX model only)."""

import logging

import numpy as np

from ..utils.device import get_providers
from ..utils.download import ModelDownloader, ModelID
from ..utils.inpainting import norm_img
from ..utils.onnx import make_session, make_session_options
from .base import InpaintModel
from .schema import Config

logger = logging.getLogger(__name__)

MODEL_FILENAME = "lama-manga-dynamic.onnx"


class LaMa(InpaintModel):
    """LaMa manga inpainting via the dynamic ONNX runtime model."""

    name = "lama"
    pad_mod = 8
    preferred_backend = "onnx"

    def init_model(self, device, *, session=None, session_factory=None, **kwargs):
        self.backend = "onnx"
        if session is not None:
            self.session = session
            return

        # The server runs on CPU only, regardless of the requested device.
        providers = get_providers("cpu")
        if session_factory is not None:
            self.session = session_factory(MODEL_FILENAME, providers=providers)
            return

        ModelDownloader.get(ModelID.LAMA_ONNX)
        onnx_path = ModelDownloader.primary_path(ModelID.LAMA_ONNX)
        self.session = make_session(
            onnx_path,
            sess_options=make_session_options(log_severity_level=3, low_mem=False),
            providers=providers,
        )

    def close(self):
        """Release the ONNX session so no model stays resident after a stage."""
        session = getattr(self, "session", None)
        self.session = None
        if session is not None:
            close = getattr(session, "close", None)
            if callable(close):
                close()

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

"""High-level text-block detector."""

import numpy as np

from ..utils.textblock import TextBlock
from .factory import DetectionEngineFactory


class TextBlockDetector:
    """Detector for finding text blocks in images."""

    def __init__(
        self,
        model_name: str = "RT-DETR-v2",
        backend: str | None = None,
    ):
        self.model_name = model_name
        self.backend = backend

    def detect(self, img: np.ndarray) -> list[TextBlock]:
        engine = DetectionEngineFactory.create_engine(self.model_name, self.backend)
        return engine.detect(img)

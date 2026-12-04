"""High-level text-block detector."""

import numpy as np

from ..utils.textblock import TextBlock
from .factory import DetectionEngineFactory
from .rtdetr_v2_onnx import RTDetrV2ONNXDetection


class TextBlockDetector:
    """Detector for finding text blocks in images."""

    def __init__(
        self,
        model_name: str = "RT-DETR-v2",
        backend: str | None = None,
        *,
        engine: RTDetrV2ONNXDetection | None = None,
        session: object | None = None,
    ):
        self.model_name = model_name
        self.backend = backend
        if engine is not None:
            self.engine = engine
        elif session is not None:
            self.engine = RTDetrV2ONNXDetection(session=session)
        else:
            self.engine = DetectionEngineFactory.create_engine(model_name, backend)

    def detect(self, img: np.ndarray) -> list[TextBlock]:
        return self.engine.detect(img)

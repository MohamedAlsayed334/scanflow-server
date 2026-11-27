"""Factory for detection engines (ONNX RT-DETR-v2 only)."""

from .base import DetectionEngine
from .rtdetr_v2_onnx import RTDetrV2ONNXDetection
from .backend import DEFAULT_DETECTION_BACKEND, resolve_detection_backend


class DetectionEngineFactory:
    """Factory for creating appropriate detection engines."""

    _engines = {}  # Cache of created engines
    _DEFAULT_BACKEND = DEFAULT_DETECTION_BACKEND

    @classmethod
    def create_engine(
        cls,
        model_name: str = "RT-DETR-v2",
        backend: str | None = None,
    ) -> DetectionEngine:
        """Create or retrieve a CPU-only ONNX detection engine."""
        effective_backend = cls._resolve_backend(backend)
        cache_key = f"{model_name}_{effective_backend}"

        if cache_key in cls._engines:
            return cls._engines[cache_key]

        engine_factories = {
            "RT-DETR-v2": cls._create_rtdetr_v2,
        }
        factory_method = engine_factories.get(model_name, cls._create_rtdetr_v2)

        engine = factory_method(effective_backend)
        engine.backend = effective_backend
        cls._engines[cache_key] = engine
        return engine

    @classmethod
    def release_all(cls) -> None:
        """Close cached ONNX engines after a request so no model stays resident."""
        engines = list(cls._engines.values())
        cls._engines.clear()
        for engine in engines:
            close = getattr(engine, "close", None)
            if callable(close):
                close()

    @classmethod
    def _resolve_backend(cls, backend: str | None = None) -> str:
        return resolve_detection_backend(backend)

    @staticmethod
    def _create_rtdetr_v2(backend: str = "onnx"):
        """Create and initialize the RT-DETR-v2 ONNX detection engine."""
        engine = RTDetrV2ONNXDetection()
        engine.initialize(device="cpu")
        return engine

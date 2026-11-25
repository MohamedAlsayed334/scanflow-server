"""Detection backend selection for the standalone server (ONNX only)."""

DEFAULT_DETECTION_BACKEND = "onnx"


def resolve_detection_backend(backend: str | None = None) -> str:
    """Return the effective detection backend.

    The desktop application also had Torch engines; those paths were removed,
    so every request resolves to the ONNX backend.
    """
    return DEFAULT_DETECTION_BACKEND

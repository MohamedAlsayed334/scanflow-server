"""CPU-only ONNX Runtime provider selection for the standalone server."""

from __future__ import annotations


def get_providers(_device: str | None = None) -> list[str]:
    """Return the CPU execution provider (the server has no GPU path)."""
    return ["CPUExecutionProvider"]

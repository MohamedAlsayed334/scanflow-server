from __future__ import annotations

import os
from typing import Any, Optional
import onnxruntime as ort


def resolve_ort_intra_op_threads(configured: int | None = None) -> int:
    """Return a CPU-friendly ONNX intra-op thread count.

    Honors ``ORT_INTRA_OP_THREADS`` (or an explicit positive ``configured``
    argument) and otherwise caps threads to ``min(4, os.cpu_count() or 2)``
    so 2-CPU hosts do not oversubscribe threads.
    """
    if configured is None:
        raw = os.environ.get("ORT_INTRA_OP_THREADS")
        if raw is not None and raw.strip():
            try:
                configured = int(raw.strip())
            except ValueError:
                configured = 0
    if configured is not None and configured > 0:
        return configured
    return max(1, min(4, os.cpu_count() or 2))


def make_session_options(
    *,
    log_severity_level: int = 3,
    low_mem: bool = False,
    intra_op_threads: int | None = None,
) -> Any:
    """Create ONNXRuntime SessionOptions with optional low-memory toggles."""

    so = ort.SessionOptions()
    try:
        so.log_severity_level = int(log_severity_level)
    except Exception:
        pass
    try:
        so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        so.intra_op_num_threads = resolve_ort_intra_op_threads(intra_op_threads)
        so.inter_op_num_threads = 1
    except Exception:
        pass

    # Default to low-memory mode (reduces peak RSS for large batches).
    if low_mem:
        # These options trade memory for speed; useful for huge batches.
        try:
            so.enable_mem_pattern = False
        except Exception:
            pass
        try:
            so.enable_cpu_mem_arena = False
        except Exception:
            pass

    return so


def make_session(
    model_path: str,
    *,
    providers: list[Any],
    sess_options: Optional[Any] = None,
) -> Any:
    """Create an ONNXRuntime InferenceSession honoring CT_ORT_* toggles."""
    so = sess_options if sess_options is not None else make_session_options()
    return ort.InferenceSession(model_path, sess_options=so, providers=providers)

"""Shared teardown for cached model engines."""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


def close_and_clear(cache: dict[str, Any]) -> None:
    """Close every cached engine and empty the cache.

    Caches may hold real ONNX engines or lightweight test stubs; a missing or
    failing ``close`` hook must never prevent the remaining engines from being
    released or leave a stale entry behind.
    """
    engines = list(cache.values())
    cache.clear()
    for engine in engines:
        close = getattr(engine, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                logger.exception("could not close a cached model engine")

"""Model storage paths for the standalone server.

The desktop application stored models under a platform-specific user data
directory.  The server instead uses the ``MODEL_DIR`` environment variable
(the same value exposed as ``Config.model_dir``), defaulting to ``./models``.
"""

from __future__ import annotations

import os
from pathlib import Path


def get_models_dir() -> Path:
    """Return the directory used to cache all downloaded models."""
    return Path(os.environ.get("MODEL_DIR", "./models")).expanduser()


# Kept as a string for compatibility with the ported downloader/model specs.
models_base_dir = str(get_models_dir())


def get_model_path(*parts: str) -> Path:
    """Return a path inside the configured model directory."""
    return get_models_dir().joinpath(*parts)

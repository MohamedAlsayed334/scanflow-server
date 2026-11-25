from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_TRANSLATOR = (
    "scanflow.translation.openai_adapter.OpenAICompatibleTranslator"
)


def _float_env(name: str, default: float) -> float:
    value = os.environ.get(name)
    return float(value) if value is not None else default


def _int_env(name: str, default: int) -> int:
    value = os.environ.get(name)
    return int(value) if value is not None else default


@dataclass(frozen=True)
class Config:
    """Runtime settings read once at process start."""

    model_dir: Path
    qt_qpa_platform: str
    translator_provider: str
    openai_base_url: str
    openai_model: str
    openai_api_key: str | None
    request_timeout_seconds: float
    max_upload_bytes: int

    @classmethod
    def from_env(cls) -> "Config":
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        api_key = os.environ.get("OPENAI_API_KEY") or None
        return cls(
            model_dir=Path(os.environ.get("MODEL_DIR", "./models")),
            qt_qpa_platform=os.environ["QT_QPA_PLATFORM"],
            translator_provider=os.environ.get(
                "TRANSLATOR_PROVIDER", DEFAULT_TRANSLATOR
            ),
            openai_base_url=os.environ.get(
                "OPENAI_BASE_URL", "https://api.openai.com/v1"
            ),
            openai_model=os.environ.get("OPENAI_MODEL", "gpt-4o-mini"),
            openai_api_key=api_key,
            request_timeout_seconds=_float_env("REQUEST_TIMEOUT_SECONDS", 120.0),
            max_upload_bytes=_int_env("MAX_UPLOAD_BYTES", 20 * 1024 * 1024),
        )

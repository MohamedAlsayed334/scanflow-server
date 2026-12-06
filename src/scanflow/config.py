from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_TRANSLATOR = "scanflow.translation.openai_adapter.OpenAICompatibleTranslator"


def _float_env(name: str, default: float) -> float:
    value = os.environ.get(name)
    return float(value) if value is not None else default


def _int_env(name: str, default: int) -> int:
    value = os.environ.get(name)
    return int(value) if value is not None else default


def _bool_env(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _csv_env(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    value = os.environ.get(name)
    if value is None:
        return default
    return tuple(item.strip() for item in value.split(",") if item.strip())


def load_env_file(env_path: Path | None = None) -> Path | None:
    """Load simple ``KEY=VALUE`` pairs into ``os.environ``.

    Explicit environment variables always win over values from the file. When
    ``env_path`` is omitted, a ``.env`` file in the working directory is used if
    present.
    """
    if env_path is None:
        env_path = Path(".env")
        if not env_path.exists():
            return None
    else:
        env_path = Path(env_path)
        if not env_path.exists():
            raise FileNotFoundError(env_path)

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        os.environ.setdefault(key, value)

    return env_path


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
    api_token: str | None = None
    admin_password: str | None = None
    admin_session_ttl_seconds: float = 43200.0
    job_ttl_seconds: float = 3600.0
    max_queued_jobs: int = 32
    max_batch_pages: int = 50
    max_batch_bytes: int = 100 * 1024 * 1024
    ocr_retry_enabled: bool = False
    ocr_min_confidence: float = 0.5
    inpaint_model: str = "aot"
    auto_install_fonts: bool = True
    auto_text_color: bool = True
    keep_models_loaded: bool = False
    ort_intra_op_threads: int = 0
    workflow_data_dir: Path = Path("./data/workflows")
    workflow_allow_commands: bool = False
    db_path: Path | None = None
    cors_allow_origins: tuple[str, ...] = ("*",)

    @classmethod
    def from_env(cls) -> "Config":
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        api_key = os.environ.get("OPENAI_API_KEY") or None
        api_token = os.environ.get("API_TOKEN") or None
        admin_password = os.environ.get("ADMIN_PASSWORD") or None
        inpaint_model = (os.environ.get("INPAINT_MODEL") or "aot").strip().lower()
        if inpaint_model not in {"aot", "lama"}:
            raise ValueError(f"Unsupported INPAINT_MODEL: {inpaint_model!r}")
        return cls(
            model_dir=Path(os.environ.get("MODEL_DIR", "./models")),
            qt_qpa_platform=os.environ["QT_QPA_PLATFORM"],
            translator_provider=os.environ.get("TRANSLATOR_PROVIDER", DEFAULT_TRANSLATOR),
            openai_base_url=os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1"),
            openai_model=os.environ.get("OPENAI_MODEL", "gpt-4o-mini"),
            openai_api_key=api_key,
            request_timeout_seconds=_float_env("REQUEST_TIMEOUT_SECONDS", 120.0),
            max_upload_bytes=_int_env("MAX_UPLOAD_BYTES", 20 * 1024 * 1024),
            api_token=api_token,
            admin_password=admin_password,
            admin_session_ttl_seconds=_float_env("ADMIN_SESSION_TTL_SECONDS", 43200.0),
            job_ttl_seconds=_float_env("JOB_TTL_SECONDS", 3600.0),
            max_queued_jobs=_int_env("MAX_QUEUED_JOBS", 32),
            max_batch_pages=_int_env("MAX_BATCH_PAGES", 50),
            max_batch_bytes=_int_env("MAX_BATCH_BYTES", 100 * 1024 * 1024),
            ocr_retry_enabled=_bool_env("OCR_RETRY_ENABLED", False),
            ocr_min_confidence=_float_env("OCR_MIN_CONFIDENCE", 0.5),
            inpaint_model=inpaint_model,
            auto_install_fonts=_bool_env("AUTO_INSTALL_FONTS", True),
            auto_text_color=_bool_env("AUTO_TEXT_COLOR", True),
            keep_models_loaded=_bool_env("KEEP_MODELS_LOADED", False),
            ort_intra_op_threads=_int_env("ORT_INTRA_OP_THREADS", 0),
            workflow_data_dir=Path(os.environ.get("WORKFLOW_DATA_DIR", "./data/workflows")),
            workflow_allow_commands=_bool_env("WORKFLOW_ALLOW_COMMANDS", False),
            db_path=Path(os.environ.get("SCANFLOW_DB_PATH", "./data/scanflow.db")),
            cors_allow_origins=_csv_env("CORS_ALLOW_ORIGINS", ("*",)),
        )

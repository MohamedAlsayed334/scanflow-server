"""Environment configuration tests: defaults, overrides and fail-fast parsing."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from scanflow.config import DEFAULT_TRANSLATOR, Config

ENV_KEYS = (
    "QT_QPA_PLATFORM",
    "MODEL_DIR",
    "TRANSLATOR_PROVIDER",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "OPENAI_MODEL",
    "REQUEST_TIMEOUT_SECONDS",
    "MAX_UPLOAD_BYTES",
    "API_TOKEN",
    "ADMIN_PASSWORD",
    "ADMIN_SESSION_TTL_SECONDS",
    "KEEP_MODELS_LOADED",
    "ORT_INTRA_OP_THREADS",
)


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_from_env_defaults_to_the_offline_safe_offscreen_platform(
    clean_env: None,
) -> None:
    config = Config.from_env()

    assert config.qt_qpa_platform == "offscreen"
    assert os.environ["QT_QPA_PLATFORM"] == "offscreen"
    assert config.model_dir == Path("models")
    assert config.translator_provider == DEFAULT_TRANSLATOR
    assert config.openai_api_key is None
    assert config.request_timeout_seconds == 120.0
    assert config.max_upload_bytes == 20 * 1024 * 1024
    assert config.api_token is None


def test_from_env_reads_provider_and_upload_limits(
    clean_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MODEL_DIR", "/tmp/models")
    monkeypatch.setenv("TRANSLATOR_PROVIDER", "scanflow.translation.stub.StubTranslator")
    monkeypatch.setenv("OPENAI_API_KEY", "stub-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.test/v1/")
    monkeypatch.setenv("OPENAI_MODEL", "test-model")
    monkeypatch.setenv("REQUEST_TIMEOUT_SECONDS", "7.5")
    monkeypatch.setenv("MAX_UPLOAD_BYTES", "4096")

    config = Config.from_env()

    assert config.model_dir == Path("/tmp/models")
    assert config.translator_provider == "scanflow.translation.stub.StubTranslator"
    assert config.openai_api_key == "stub-key"
    assert config.openai_base_url == "https://example.test/v1/"
    assert config.openai_model == "test-model"
    assert config.request_timeout_seconds == 7.5
    assert config.max_upload_bytes == 4096


def test_from_env_treats_an_empty_api_key_as_unconfigured(
    clean_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "")

    assert Config.from_env().openai_api_key is None


def test_from_env_reads_api_token_when_set(
    clean_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("API_TOKEN", "secret-token")

    assert Config.from_env().api_token == "secret-token"


def test_from_env_treats_empty_api_token_as_none(
    clean_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("API_TOKEN", "")

    assert Config.from_env().api_token is None


def test_from_env_reads_admin_password_and_session_ttl(
    clean_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ADMIN_PASSWORD", "admin-secret")
    monkeypatch.setenv("ADMIN_SESSION_TTL_SECONDS", "600")

    config = Config.from_env()

    assert config.admin_password == "admin-secret"
    assert config.admin_session_ttl_seconds == 600.0


def test_from_env_treats_empty_admin_password_as_none(
    clean_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ADMIN_PASSWORD", "")

    assert Config.from_env().admin_password is None


@pytest.mark.parametrize(
    ("key", "value"),
    [("REQUEST_TIMEOUT_SECONDS", "not-a-number"), ("MAX_UPLOAD_BYTES", "1.5")],
)
def test_from_env_rejects_invalid_numeric_values(
    clean_env: None, monkeypatch: pytest.MonkeyPatch, key: str, value: str
) -> None:
    monkeypatch.setenv(key, value)

    with pytest.raises(ValueError):
        Config.from_env()


def test_from_env_reads_model_caching_and_ort_threads(
    clean_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    defaults = Config.from_env()
    assert defaults.keep_models_loaded is False
    assert defaults.ort_intra_op_threads == 0

    monkeypatch.setenv("KEEP_MODELS_LOADED", "true")
    monkeypatch.setenv("ORT_INTRA_OP_THREADS", "2")
    configured = Config.from_env()
    assert configured.keep_models_loaded is True
    assert configured.ort_intra_op_threads == 2

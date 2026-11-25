from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from scanflow.app import create_app
from scanflow.config import DEFAULT_TRANSLATOR


def make_config(**overrides: object):
    from scanflow.config import Config

    values = dict(
        model_dir=Path("./models"),
        qt_qpa_platform="offscreen",
        translator_provider=DEFAULT_TRANSLATOR,
        openai_base_url="https://example.test/v1",
        openai_model="test-model",
        openai_api_key="stub-key",
        request_timeout_seconds=5.0,
        max_upload_bytes=1024,
    )
    values.update(overrides)
    return Config(**values)


def test_health_reports_configured_default_provider() -> None:
    client = TestClient(create_app(make_config()))

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "models": "not_loaded",
        "provider": "configured",
    }


def test_health_reports_missing_default_key() -> None:
    client = TestClient(create_app(make_config(openai_api_key=None)))

    response = client.get("/health")

    assert response.status_code == 503
    assert response.json()["provider"] == "unconfigured"


def test_health_uses_custom_provider_readiness() -> None:
    config = make_config(
        translator_provider="scanflow.translation.stub.StubTranslator"
    )
    client = TestClient(create_app(config))

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["provider"] == "configured"


def test_health_reports_503_for_unloadable_provider() -> None:
    config = make_config(translator_provider="no_such_module.Provider")
    client = TestClient(create_app(config))

    response = client.get("/health")

    assert response.status_code == 503
    assert response.json()["provider"] == "unconfigured"


def test_health_reports_503_when_readiness_check_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class BrokenProvider:
        def __init__(self, config) -> None:
            pass

        def is_configured(self) -> bool:
            raise RuntimeError("readiness check failed")

    monkeypatch.setattr(
        "scanflow.translation.factory._resolve", lambda path: BrokenProvider
    )
    client = TestClient(create_app(make_config()))

    response = client.get("/health")

    assert response.status_code == 503
    assert response.json()["provider"] == "unconfigured"

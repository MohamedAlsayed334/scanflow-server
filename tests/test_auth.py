"""Offline API auth tests (stubbed pipeline, no model downloads)."""

from __future__ import annotations

import importlib
from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from scanflow.config import Config
from scanflow.pipeline.translation_pipeline import TranslationResult

app_module = importlib.import_module("scanflow.app")


class _StubPipeline:
    def translate(self, request):
        return TranslationResult(
            png_bytes=_raw_png_bytes(),
            detected_source_lang="ja",
            text_block_count=1,
        )


class _SpyPipeline:
    def __init__(self) -> None:
        self.calls = 0

    def translate(self, request):
        self.calls += 1
        return TranslationResult(
            png_bytes=_raw_png_bytes(),
            detected_source_lang="ja",
            text_block_count=1,
        )


def _raw_png_bytes() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (160, 100), "white").save(buffer, format="PNG")
    return buffer.getvalue()


def _make_config(api_token: str | None) -> Config:
    return Config(
        model_dir=Path("models"),
        qt_qpa_platform="offscreen",
        translator_provider="scanflow.translation.stub.StubTranslator",
        openai_base_url="https://api.openai.com/v1",
        openai_model="gpt-4o-mini",
        openai_api_key=None,
        request_timeout_seconds=120.0,
        max_upload_bytes=20 * 1024 * 1024,
        api_token=api_token,
    )


def _make_app(api_token: str | None, pipeline=None):
    return app_module.create_app(
        config=_make_config(api_token),
        pipeline=pipeline or _StubPipeline(),
    )


def test_translate_image_works_without_auth_when_api_token_not_set() -> None:
    app = _make_app(api_token=None)
    with TestClient(app) as client:
        response = client.post(
            "/translate-image",
            data={"target_lang": "en"},
            files={"file": ("page.png", _raw_png_bytes(), "image/png")},
        )
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"


def test_health_still_accessible_when_api_token_set() -> None:
    app = _make_app(api_token="secret-token")
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["provider"] == "configured"


def test_translate_image_requires_token_when_configured() -> None:
    spy = _SpyPipeline()
    app = _make_app(api_token="secret-token", pipeline=spy)

    with TestClient(app) as client:
        res_no = client.post(
            "/translate-image",
            data={"target_lang": "en"},
            files={"file": ("page.png", _raw_png_bytes(), "image/png")},
        )
        assert res_no.status_code == 401
        assert res_no.headers.get("WWW-Authenticate") == "Bearer"
        assert res_no.json()["detail"] == "invalid or missing API token"

        res_wrong = client.post(
            "/translate-image",
            data={"target_lang": "en"},
            files={"file": ("page.png", _raw_png_bytes(), "image/png")},
            headers={"Authorization": "Bearer wrong"},
        )
        assert res_wrong.status_code == 401
        assert res_wrong.headers.get("WWW-Authenticate") == "Bearer"
        assert res_wrong.json()["detail"] == "invalid or missing API token"

    assert spy.calls == 0


def test_translate_image_accepts_bearer_or_api_key_when_configured() -> None:
    app = _make_app(api_token="secret-token")

    with TestClient(app) as client:
        res_bearer = client.post(
            "/translate-image",
            data={"target_lang": "en"},
            files={"file": ("page.png", _raw_png_bytes(), "image/png")},
            headers={"Authorization": "Bearer secret-token"},
        )
        assert res_bearer.status_code == 200
        assert res_bearer.headers["content-type"] == "image/png"

        res_api_key = client.post(
            "/translate-image",
            data={"target_lang": "en"},
            files={"file": ("page.png", _raw_png_bytes(), "image/png")},
            headers={"X-API-Key": "secret-token"},
        )
        assert res_api_key.status_code == 200
        assert res_api_key.headers["content-type"] == "image/png"

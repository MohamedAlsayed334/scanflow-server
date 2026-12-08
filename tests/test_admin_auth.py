"""Offline tests for the separate Admin Studio password and API token."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from scanflow.app import create_app
from scanflow.config import Config
from scanflow.pipeline.translation_pipeline import TranslationResult


def _raw_png_bytes() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (160, 100), "white").save(buffer, format="PNG")
    return buffer.getvalue()


class _StubPipeline:
    def translate(self, request):
        return TranslationResult(
            png_bytes=_raw_png_bytes(),
            detected_source_lang="ja",
            text_block_count=1,
        )


def _make_config(
    *,
    api_token: str | None = None,
    admin_password: str | None = None,
) -> Config:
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
        admin_password=admin_password,
    )


def _make_app(**kwargs) -> object:
    return create_app(_make_config(**kwargs), pipeline=_StubPipeline())


def _translate(client: TestClient, headers: dict[str, str] | None = None):
    return client.post(
        "/translate-image",
        data={"target_lang": "en"},
        files={"file": ("page.png", _raw_png_bytes(), "image/png")},
        headers=headers or {},
    )


def test_admin_login_requires_admin_password_not_api_token() -> None:
    app = _make_app(api_token="api-secret", admin_password="admin-secret")

    with TestClient(app) as client:
        api_token_as_password = client.post(
            "/admin/login", json={"password": "api-secret"}
        )
        assert api_token_as_password.status_code == 401

        login = client.post("/admin/login", json={"password": "admin-secret"})
        assert login.status_code == 200
        assert login.json()["authenticated"] is True
        assert "scanflow_admin_session" in login.cookies

        session = client.get("/admin/session")
        assert session.json()["authenticated"] is True
        assert session.json()["login_mode"] == "admin_password"
        assert session.json()["api_token_required"] is True


def test_admin_session_authorizes_api_requests_without_api_token_header() -> None:
    app = _make_app(api_token="api-secret", admin_password="admin-secret")

    with TestClient(app) as client:
        assert _translate(client).status_code == 401
        assert _translate(client, {"Authorization": "Bearer api-secret"}).status_code == 200

        assert client.post("/admin/login", json={"password": "admin-secret"}).status_code == 200
        assert _translate(client).status_code == 200

        client.post("/admin/logout")
        assert _translate(client).status_code == 401


def test_admin_login_falls_back_to_api_token_when_admin_password_unset() -> None:
    app = _make_app(api_token="api-secret", admin_password=None)

    with TestClient(app) as client:
        assert client.post("/admin/login", json={"password": "api-secret"}).status_code == 200
        assert client.get("/admin/session").json()["login_mode"] == "api_token"


def test_admin_login_is_open_when_both_credentials_are_unset() -> None:
    app = _make_app(api_token=None, admin_password=None)

    with TestClient(app) as client:
        assert client.post("/admin/login", json={"password": ""}).status_code == 200
        session = client.get("/admin/session").json()
        assert session["authenticated"] is True
        assert session["login_mode"] == "open"


def test_admin_token_reveal_and_verify_require_admin_session() -> None:
    app = _make_app(api_token="api-secret", admin_password="admin-secret")

    with TestClient(app) as client:
        assert client.get("/admin/api-token").status_code == 401
        assert (
            client.post("/admin/api-token/verify", json={"token": "api-secret"}).status_code
            == 401
        )

        assert client.post("/admin/login", json={"password": "admin-secret"}).status_code == 200
        reveal = client.get("/admin/api-token")
        assert reveal.status_code == 200
        assert reveal.json() == {"configured": True, "api_token": "api-secret"}

        assert (
            client.post("/admin/api-token/verify", json={"token": "api-secret"}).json()["valid"]
            is True
        )
        assert (
            client.post("/admin/api-token/verify", json={"token": "wrong"}).json()["valid"]
            is False
        )


def test_info_reports_the_two_auth_layers_separately() -> None:
    app = _make_app(api_token="api-secret", admin_password="admin-secret")

    with TestClient(app) as client:
        info = client.get("/v2/info").json()
        assert info["auth_required"] is True
        assert info["api_token_required"] is True
        assert info["admin_auth_required"] is True
        assert info["admin_login_mode"] == "admin_password"


def test_admin_ui_ships_the_admin_console() -> None:
    app = _make_app(api_token="api-secret", admin_password="admin-secret")

    with TestClient(app) as client:
        home = client.get("/admin")
        assert home.status_code == 200
        # SPA shell served
        assert '<div id="root">' in home.text
        assert '/static/' in home.text
        # section routes also serve the SPA (HTML navigation)
        for route in ("/admin/studio", "/admin/workflows"):
            r = client.get(route)
            assert r.status_code == 200
            assert '<div id="root">' in r.text
        settings_page = client.get("/admin/settings", headers={"Accept":"text/html"})
        assert settings_page.status_code == 200
        assert '<div id="root">' in settings_page.text

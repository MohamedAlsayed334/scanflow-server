"""Offline tests for AOT inpainting, auto-fonts, fence parsing, CORS, and Admin UI."""

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from scanflow.app import create_app
from scanflow.config import DEFAULT_TRANSLATOR, Config
from scanflow.inpainting import AOT, InpaintingHandler
from scanflow.pipeline.inpainting_stage import erase_original_text
from scanflow.pipeline.translation_pipeline import (
    PipelineStages,
    TranslationPipeline,
)
from scanflow.rendering import fonts as fonts_module
from scanflow.translation import OpenAICompatibleTranslator
from scanflow.utils.textblock import TextBlock


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (100, 80), "white").save(buf, format="PNG")
    return buf.getvalue()


class _StubAOTSession:
    def __init__(self) -> None:
        self.inputs_seen: list[tuple[np.ndarray, np.ndarray]] = []
        self.closed = False

    def get_inputs(self) -> list[SimpleNamespace]:
        return [SimpleNamespace(name="image"), SimpleNamespace(name="mask")]

    def run(self, _outputs, feeds: dict[str, np.ndarray]) -> list[np.ndarray]:
        img = feeds["image"]
        msk = feeds["mask"]
        self.inputs_seen.append((img.copy(), msk.copy()))
        # Return valid [-1, 1] image with masked pixels filled to 0.0 (mid-gray 128)
        out = img.copy()
        out[0, :, msk[0, 0] >= 0.5] = 0.0
        return [out]

    def close(self) -> None:
        self.closed = True


def test_aot_inpainting_normalizes_zeros_mask_and_closes_session() -> None:
    session = _StubAOTSession()
    page = np.full((64, 96, 3), 255, dtype=np.uint8)
    page[16:28, 20:40] = 0
    block = TextBlock(
        text_bbox=np.array([16, 12, 44, 32]),
        text="Hello",
        translation="World",
    )

    def factory(model_name: str, *, providers: list[str]) -> _StubAOTSession:
        assert model_name == "aot.onnx"
        assert providers == ["CPUExecutionProvider"]
        return session

    cleaned = erase_original_text(
        page,
        [block],
        inpaint_model="aot",
        session_factory=factory,
    )

    assert session.closed is True
    assert session.inputs_seen
    img_in, mask_in = session.inputs_seen[0]
    # Masked pixels were zeroed before inference
    assert img_in.dtype == np.float32
    assert np.all(img_in[0, :, mask_in[0, 0] >= 0.5] == 0.0)
    assert cleaned.shape == page.shape
    assert cleaned.dtype == np.uint8
    assert AOT.name == "aot"


def test_inpainting_handler_rejects_unknown_model() -> None:
    with pytest.raises(ValueError, match="Unsupported inpainting model"):
        InpaintingHandler(model_name="unknown-model")


def test_openai_adapter_strips_markdown_code_fences() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '```json\n["مرحبا", "عالم"]\n```'}}]},
        )

    cfg = Config(
        model_dir=Path("models"),
        qt_qpa_platform="offscreen",
        translator_provider=DEFAULT_TRANSLATOR,
        openai_base_url="https://example.test/v1",
        openai_model="oc/big-pickle",
        openai_api_key="key",
        request_timeout_seconds=10.0,
        max_upload_bytes=1024,
    )
    client = httpx.Client(
        transport=httpx.MockTransport(handler), base_url="https://example.test/v1"
    )
    translator = OpenAICompatibleTranslator(cfg, client=client)

    assert translator.translate(["Hello", "World"], source_lang="en", target_lang="ar") == [
        "مرحبا",
        "عالم",
    ]


def test_font_auto_install_downloads_and_registers_when_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("MODEL_DIR", str(tmp_path))
    downloaded: list[tuple[str, str]] = []
    registered: list[str] = []

    def fake_download(url: str, dst: str, hash_prefix=None, progress=False) -> None:
        downloaded.append((url, dst))
        Path(dst).write_bytes(b"fake-ttf")

    class FakeQFontDatabase:
        @staticmethod
        def families() -> list[str]:
            return ["DejaVu Sans"]

        @staticmethod
        def addApplicationFont(path: str) -> int:
            registered.append(path)
            return 7

        @staticmethod
        def applicationFontFamilies(font_id: int) -> list[str]:
            assert font_id == 7
            return ["Noto Naskh Arabic"]

    monkeypatch.setattr(fonts_module, "download_url_to_file", fake_download)
    monkeypatch.setattr(fonts_module, "QFontDatabase", FakeQFontDatabase)

    resolved = fonts_module.resolve_font_family("ar", "", auto_install=True)
    assert resolved == "Noto Naskh Arabic"
    assert len(downloaded) == 1
    assert downloaded[0][1].endswith("NotoNaskhArabic.ttf")
    assert len(registered) == 1


def test_admin_ui_info_auth_cors_and_model_font_selection() -> None:
    seen: dict[str, object] = {}

    def prepare(data, *, source_lang, max_upload_bytes):
        return SimpleNamespace(
            page=np.full((80, 100, 3), 255, dtype=np.uint8),
            text_blocks=[TextBlock(text_bbox=np.array([10, 10, 50, 40]), source_lang="zh")],
            source_lang="zh",
            detected_source_lang="zh",
        )

    def recognize(page, text_blocks, *, source_lang):
        text_blocks[0].text = "你好"
        return text_blocks

    def translate(texts, *, source_lang, target_lang, extra_context):
        return ["مرحبا"]

    def erase(page, text_blocks, *, inpaint_model="lama"):
        seen["inpaint_model"] = inpaint_model
        return page

    def render(page, text_blocks, *, target_lang, font_family="", auto_install_fonts=False):
        seen["font_family"] = font_family
        seen["auto_install_fonts"] = auto_install_fonts
        return SimpleNamespace(
            png_bytes=b"\x89PNG\r\n\x1a\nrendered",
            text_block_count=1,
            font_family=font_family or "Noto Naskh Arabic",
        )

    config = Config(
        model_dir=Path("models"),
        qt_qpa_platform="offscreen",
        translator_provider="scanflow.translation.stub.StubTranslator",
        openai_base_url="https://example.test/v1",
        openai_model="oc/big-pickle",
        openai_api_key=None,
        request_timeout_seconds=10.0,
        max_upload_bytes=1024 * 1024,
        api_token="admin-secret",
        inpaint_model="aot",
        auto_install_fonts=True,
        cors_allow_origins=("https://manhua.example",),
    )
    stages = PipelineStages(
        prepare_page=prepare,
        recognize=recognize,
        translate=translate,
        erase=erase,
        render=render,
        cleanup=lambda: None,
    )
    app = create_app(config, pipeline=TranslationPipeline(config, stages=stages))

    with TestClient(app) as client:
        # Public admin UI + SPA routes
        home = client.get("/")
        assert home.status_code == 200
        assert '<div id="root">' in home.text
        for route in ("/admin", "/admin/studio"):
            r = client.get(route)
            assert r.status_code == 200
            assert '<div id="root">' in r.text
        # /admin/settings is both an API endpoint and SPA route; browser nav gets SPA.
        spa = client.get("/admin/settings", headers={"Accept": "text/html"})
        assert spa.status_code == 200
        assert '<div id="root">' in spa.text

        # Capabilities endpoint + CORS
        info = client.get("/v2/info", headers={"Origin": "https://manhua.example"})
        assert info.status_code == 200
        assert info.headers.get("access-control-allow-origin") == "https://manhua.example"
        body = info.json()
        assert body["auth_required"] is True
        assert body["default_inpaint_model"] == "aot"
        assert body["inpaint_models"] == ["aot", "lama"]
        assert any(p["family"] == "Noto Naskh Arabic" for p in body["font_presets"])

        # Token verification endpoint for Admin login
        assert client.get("/v2/auth/verify").status_code == 401
        assert (
            client.get(
                "/v2/auth/verify",
                headers={"Authorization": "Bearer admin-secret"},
            ).status_code
            == 200
        )

        # Reject invalid inpaint_model
        bad_model = client.post(
            "/translate-image",
            headers={"Authorization": "Bearer admin-secret"},
            files={"file": ("page.png", _png_bytes(), "image/png")},
            data={"target_lang": "ar", "inpaint_model": "invalid-model"},
        )
        assert bad_model.status_code == 400

        # Valid request passes inpaint_model and font_family and sets response headers
        res = client.post(
            "/translate-image",
            headers={
                "Authorization": "Bearer admin-secret",
                "Origin": "https://manhua.example",
            },
            files={"file": ("page.png", _png_bytes(), "image/png")},
            data={
                "target_lang": "ar",
                "inpaint_model": "aot",
                "font_family": "Cairo",
            },
        )
        assert res.status_code == 200
        assert res.headers["X-Inpaint-Model"] == "aot"
        assert res.headers["X-Font-Family"] == "Cairo"
        assert seen == {
            "inpaint_model": "aot",
            "font_family": "Cairo",
            "auto_install_fonts": True,
        }


def test_config_reads_inpaint_font_and_cors_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INPAINT_MODEL", "lama")
    monkeypatch.setenv("AUTO_INSTALL_FONTS", "false")
    monkeypatch.setenv("CORS_ALLOW_ORIGINS", "https://a.test, https://b.test")

    cfg = Config.from_env()
    assert cfg.inpaint_model == "lama"
    assert cfg.auto_install_fonts is False
    assert cfg.cors_allow_origins == ("https://a.test", "https://b.test")

    monkeypatch.setenv("CORS_ALLOW_ORIGINS", "")
    assert Config.from_env().cors_allow_origins == ()

    monkeypatch.setenv("INPAINT_MODEL", "bogus")
    with pytest.raises(ValueError, match="Unsupported INPAINT_MODEL"):
        Config.from_env()

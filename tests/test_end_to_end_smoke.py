"""One end-to-end Page translation smoke test, fully offline.

The real API, orchestration and configured stub provider run end to end.
Every stage that would load model weights or use fonts is replaced by a stub,
and the configured model directory stays empty.
"""

from __future__ import annotations

from dataclasses import replace
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image

from scanflow.app import create_app
from scanflow.config import Config
from scanflow.detection.page_detection import PreparedPage
from scanflow.pipeline.translation_pipeline import PipelineStages, TranslationPipeline
from scanflow.utils.textblock import TextBlock


def encode_page() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (160, 100), "white").save(buffer, format="PNG")
    return buffer.getvalue()


def make_config(model_dir: Path) -> Config:
    return Config(
        model_dir=model_dir,
        qt_qpa_platform="offscreen",
        translator_provider="scanflow.translation.stub.StubTranslator",
        openai_base_url="https://example.test/v1",
        openai_model="unused-model",
        openai_api_key=None,
        request_timeout_seconds=10.0,
        max_upload_bytes=1024 * 1024,
    )


def test_stubbed_page_translation_returns_rendered_png_with_response_headers(
    tmp_path: Path,
) -> None:
    rendered_blocks: list[TextBlock] = []
    cleanup_calls: list[int] = []
    page = np.full((100, 160, 3), 255, dtype=np.uint8)
    blocks = [
        TextBlock(text_bbox=np.array([10, 10, 70, 40]), source_lang="ja"),
        TextBlock(text_bbox=np.array([90, 10, 150, 40]), source_lang="ja"),
    ]

    def prepare(data, *, source_lang, max_upload_bytes) -> PreparedPage:
        assert data.startswith(b"\x89PNG")
        return PreparedPage(
            page=page,
            text_blocks=blocks,
            source_lang="ja",
        )

    def recognize(page, text_blocks, *, source_lang) -> list[TextBlock]:
        for block, text in zip(text_blocks, ("Hello", "World")):
            block.text = text
        return list(text_blocks)

    def erase(page, text_blocks) -> np.ndarray:
        return page

    def render(page, text_blocks, *, target_lang) -> SimpleNamespace:
        rendered_blocks.extend(text_blocks)
        return SimpleNamespace(
            png_bytes=b"\x89PNG\r\n\x1a\nstub-rendered-page", text_block_count=2
        )

    def cleanup() -> None:
        cleanup_calls.append(1)

    config = make_config(tmp_path)
    stages = replace(
        PipelineStages.for_config(config),
        prepare_page=prepare,
        recognize=recognize,
        erase=erase,
        render=render,
        cleanup=cleanup,
    )
    client = TestClient(create_app(config, pipeline=TranslationPipeline(config, stages=stages)))

    response = client.post(
        "/translate-image",
        files={"file": ("page.png", encode_page(), "image/png")},
        data={
            "target_lang": "ar",
            "extra_context": "a fantasy comic, never rendered",
        },
    )

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content.startswith(b"\x89PNG\r\n\x1a\n")
    assert response.headers["X-Detected-Source-Lang"] == "ja"
    assert response.headers["X-Text-Block-Count"] == "2"
    assert [block.translation for block in rendered_blocks] == ["[ar] Hello", "[ar] World"]
    assert all("fantasy comic" not in block.translation for block in rendered_blocks)
    assert cleanup_calls == [1]
    assert list(tmp_path.rglob("*")) == []


def test_keep_models_loaded_skips_per_request_model_teardown(tmp_path: Path) -> None:
    cleanup_calls: list[int] = []
    release_calls: list[str] = []
    page = np.full((100, 160, 3), 255, dtype=np.uint8)
    blocks = [TextBlock(text_bbox=np.array([10, 10, 70, 40]), source_lang="en")]

    config = replace(make_config(tmp_path), keep_models_loaded=True)
    stages = PipelineStages(
        prepare_page=lambda data, *, source_lang, max_upload_bytes: PreparedPage(
            page=page, text_blocks=blocks, source_lang="en"
        ),
        recognize=lambda p, blks, *, source_lang: [setattr(b, "text", "Hello") or b for b in blks],
        translate=lambda texts, **kw: ["مرحبا" for _ in texts],
        erase=lambda p, blks: p,
        render=lambda p, blks, *, target_lang: SimpleNamespace(
            png_bytes=b"\x89PNG\r\n\x1a\nstub", text_block_count=1
        ),
        release_detection=lambda: release_calls.append("detection"),
        release_ocr=lambda: release_calls.append("ocr"),
        release_inpainter=lambda: release_calls.append("inpaint"),
        release_renderer=lambda: release_calls.append("render"),
        cleanup=lambda: cleanup_calls.append(1),
    )
    client = TestClient(create_app(config, pipeline=TranslationPipeline(config, stages=stages)))

    response = client.post(
        "/translate-image",
        files={"file": ("page.png", encode_page(), "image/png")},
        data={"target_lang": "ar"},
    )

    assert response.status_code == 200
    assert release_calls == []
    assert cleanup_calls == []

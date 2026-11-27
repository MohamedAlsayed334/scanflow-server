"""API tests for the synchronous Page translation endpoint.

Every model-bearing stage is stubbed: no weights, network or fonts are used.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from scanflow.app import create_app
from scanflow.config import Config, DEFAULT_TRANSLATOR
from scanflow.detection.factory import DetectionEngineFactory
from scanflow.detection.page_detection import PreparedPage
from scanflow.ocr.factory import OCRFactory
from scanflow.pipeline.translation_pipeline import (
    PipelineStages,
    TranslationPipeline,
)
from scanflow.translation import TranslationError
from scanflow.utils.textblock import TextBlock


PNG_BYTES = b"\x89PNG\r\n\x1a\nstub-encoded-page"


def encode_page(width: int = 320, height: int = 200) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (width, height), "white").save(buffer, format="PNG")
    return buffer.getvalue()


def make_config(**overrides: object) -> Config:
    values = dict(
        model_dir=Path("./models"),
        qt_qpa_platform="offscreen",
        translator_provider=DEFAULT_TRANSLATOR,
        openai_base_url="https://example.test/v1",
        openai_model="test-model",
        openai_api_key="stub-key",
        request_timeout_seconds=5.0,
        max_upload_bytes=20 * 1024 * 1024,
    )
    values.update(overrides)
    return Config(**values)


def make_page() -> np.ndarray:
    return np.full((200, 320, 3), 255, dtype=np.uint8)


def make_block(index: int = 0) -> TextBlock:
    return TextBlock(
        text_bbox=np.array([10 + index * 90, 20, 80 + index * 90, 70]),
        text="",
        source_lang="ja",
    )


class StubStages:
    """Records stage inputs and returns deterministic pipeline results."""

    def __init__(
        self,
        *,
        blocks: list[TextBlock] | None = None,
        source_lang: str = "ja",
        texts: tuple[str, ...] = ("Hello", "World"),
        translations: list[str] | None = None,
        rendered_count: int | None = None,
        png_bytes: bytes = PNG_BYTES,
        translate_error: Exception | None = None,
        on_prepare: Callable[[], None] | None = None,
        cleanup_done: threading.Event | None = None,
    ) -> None:
        self.translate_error = translate_error
        self.on_prepare = on_prepare
        self.cleanup_done = cleanup_done
        self.blocks = blocks if blocks is not None else [make_block(0), make_block(1)]
        self.source_lang = source_lang
        self.texts = texts
        self.translations = translations
        self.rendered_count = rendered_count
        self.png_bytes = png_bytes
        self.calls: list[str] = []
        self.releases: list[str] = []
        self.translate_calls: list[dict[str, object]] = []
        self.render_blocks: list[TextBlock] = []
        self.cleanup_calls = 0

    def _release(self, name: str) -> None:
        self.releases.append(name)

    def as_pipeline_stages(self) -> PipelineStages:
        return PipelineStages(
            prepare_page=self.prepare_page,
            recognize=self.recognize,
            translate=self.translate,
            erase=self.erase,
            render=self.render,
            release_detection=lambda: self._release("detection"),
            release_ocr=lambda: self._release("ocr"),
            release_inpainter=lambda: self._release("inpainter"),
            release_renderer=lambda: self._release("renderer"),
            cleanup=self.cleanup,
        )

    def prepare_page(self, data: bytes, *, source_lang: str | None, max_upload_bytes: int) -> PreparedPage:
        self.calls.append("prepare")
        assert data
        if self.on_prepare is not None:
            self.on_prepare()
        return PreparedPage(
            page=make_page(),
            text_blocks=self.blocks,
            source_lang=self.source_lang,
        )

    def recognize(self, page: np.ndarray, text_blocks: list[TextBlock], *, source_lang: str | None) -> list[TextBlock]:
        self.calls.append("ocr")
        assert page.shape == (200, 320, 3)
        for block, text in zip(text_blocks, self.texts):
            block.text = text
        return text_blocks

    def translate(
        self,
        texts: list[str],
        *,
        source_lang: str | None,
        target_lang: str,
        extra_context: str | None,
    ) -> list[str]:
        self.calls.append("translate")
        self.translate_calls.append(
            {
                "texts": list(texts),
                "source_lang": source_lang,
                "target_lang": target_lang,
                "extra_context": extra_context,
            }
        )
        if self.translate_error is not None:
            raise self.translate_error
        if self.translations is not None:
            return self.translations
        return [f"Translated: {text}" for text in texts]

    def erase(self, page: np.ndarray, text_blocks: list[TextBlock]) -> np.ndarray:
        self.calls.append("erase")
        return page

    def render(self, page: np.ndarray, text_blocks: list[TextBlock], *, target_lang: str) -> object:
        self.calls.append("render")
        self.render_blocks = list(text_blocks)
        count = self.rendered_count
        if count is None:
            count = sum(1 for block in text_blocks if block.translation.strip())
        return SimpleNamespace(png_bytes=self.png_bytes, text_block_count=count)

    def cleanup(self) -> None:
        self.cleanup_calls += 1
        if self.cleanup_done is not None:
            self.cleanup_done.set()


def make_client(stages: StubStages, config: Config | None = None) -> TestClient:
    settings = config or make_config()
    pipeline = TranslationPipeline(settings, stages=stages.as_pipeline_stages())
    return TestClient(create_app(settings, pipeline=pipeline))


def post_page(
    client: TestClient,
    *,
    file: tuple[str, bytes, str] | None = None,
    **overrides: object,
):
    data = {
        "target_lang": "ar",
        "source_lang": "ja",
        "extra_context": "a fantasy comic",
    }
    data.update(overrides)
    upload = file or ("page.png", encode_page(), "image/png")
    return client.post(
        "/translate-image",
        files={"file": upload},
        data=data,
    )


def test_translate_image_returns_png_with_detected_language_and_rendered_block_count() -> None:
    stages = StubStages()
    client = make_client(stages)

    response = post_page(client)

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content == PNG_BYTES
    assert response.headers["X-Detected-Source-Lang"] == "ja"
    assert response.headers["X-Text-Block-Count"] == "2"
    assert stages.calls == ["prepare", "ocr", "translate", "erase", "render"]
    assert stages.releases == ["detection", "ocr", "inpainter", "renderer"]
    assert stages.translate_calls[0]["extra_context"] == "a fantasy comic"
    assert stages.translate_calls[0]["target_lang"] == "ar"
    assert stages.cleanup_calls == 1


def test_rendered_block_count_excludes_empty_ocr_and_translation() -> None:
    stages = StubStages(
        blocks=[make_block(0), make_block(1), make_block(2)],
        texts=("Hello", "", "Third"),
        translations=["Translated one", "   "],
    )

    response = post_page(make_client(stages))

    assert response.status_code == 200
    assert response.headers["X-Text-Block-Count"] == "1"
    assert stages.translate_calls[0]["texts"] == ["Hello", "Third"]
    assert [block.translation for block in stages.render_blocks] == [
        "Translated one",
        "",
        "",
    ]
    assert all("fantasy comic" not in block.translation for block in stages.render_blocks)


@pytest.mark.parametrize(
    ("files", "data"),
    [
        (None, {"target_lang": "ar"}),
        ({"file": ("page.png", encode_page(), "image/png")}, {}),
        ({"file": ("page.png", encode_page(), "image/png")}, {"target_lang": "zh"}),
        (
            {"file": ("page.png", encode_page(), "image/png")},
            {"target_lang": "ar", "source_lang": "fr"},
        ),
        ({"file": ("page.png", b"", "image/png")}, {"target_lang": "ar"}),
        ({"file": ("page.png", b"not a page", "image/png")}, {"target_lang": "ar"}),
    ],
)
def test_translate_image_rejects_invalid_requests_without_running_stages(
    files: dict[str, tuple[str, bytes, str]] | None, data: dict[str, str]
) -> None:
    stages = StubStages()
    client = make_client(stages)
    options = {} if files is None else {"files": files}

    response = client.post("/translate-image", data=data, **options)

    assert response.status_code == 400
    assert stages.calls == []


def test_translate_image_rejects_unsupported_page_format() -> None:
    buffer = BytesIO()
    Image.new("RGB", (32, 32), "white").save(buffer, format="BMP")
    stages = StubStages()

    response = post_page(
        make_client(stages), file=("page.bmp", buffer.getvalue(), "image/bmp")
    )

    assert response.status_code == 400
    assert stages.calls == []


def test_translate_image_rejects_oversized_page() -> None:
    stages = StubStages()
    client = make_client(stages, make_config(max_upload_bytes=64))

    response = post_page(client)

    assert response.status_code == 400
    assert stages.calls == []


@pytest.mark.parametrize(
    "blocks_and_texts",
    [
        ([], ("",)),
        ([make_block(0)], ("",)),
    ],
)
def test_translate_image_returns_422_when_no_text_detected(
    blocks_and_texts: tuple[list[TextBlock], tuple[str, ...]],
) -> None:
    blocks, texts = blocks_and_texts
    stages = StubStages(blocks=blocks, texts=texts)

    response = post_page(make_client(stages))

    assert response.status_code == 422
    assert response.content != PNG_BYTES
    assert "translate" not in stages.calls
    assert "render" not in stages.calls
    assert stages.cleanup_calls == 1


def test_translate_image_returns_504_when_translation_fails() -> None:
    stages = StubStages(translate_error=TranslationError("provider is down"))

    response = post_page(make_client(stages))

    assert response.status_code == 504
    assert response.content != PNG_BYTES
    assert "erase" not in stages.calls
    assert "render" not in stages.calls
    assert stages.cleanup_calls == 1


def test_translate_image_returns_504_when_translation_count_is_wrong() -> None:
    stages = StubStages(translations=["only one"])

    response = post_page(make_client(stages))

    assert response.status_code == 504
    assert "render" not in stages.calls
    assert stages.cleanup_calls == 1


def test_slow_blocking_stage_is_cut_off_by_the_hard_wall_clock() -> None:
    """A blocking stage cannot overrun the request budget, even with a fake clock removed."""
    release_prepare = threading.Event()
    cleanup_done = threading.Event()
    stages = StubStages(
        on_prepare=lambda: release_prepare.wait(5),
        cleanup_done=cleanup_done,
    )
    client = make_client(stages, make_config(request_timeout_seconds=0.05))

    started = time.monotonic()
    response = post_page(client)
    elapsed = time.monotonic() - started

    assert response.status_code == 504
    assert elapsed < 1.0, "the response must arrive near the configured timeout"
    assert response.content != PNG_BYTES
    assert stages.calls == ["prepare"]

    # Let the abandoned worker return, then prove it runs no further stages.
    release_prepare.set()
    assert cleanup_done.wait(2)
    assert stages.calls == ["prepare"]
    assert stages.cleanup_calls == 1


def test_stage_release_hooks_are_tolerant_of_a_failing_stub_hook() -> None:
    stages = StubStages()

    def broken_release() -> None:
        raise RuntimeError("stub release hook failure")

    pipeline_stages = replace(
        stages.as_pipeline_stages(), release_ocr=broken_release
    )
    config = make_config()
    client = TestClient(
        create_app(
            config,
            pipeline=TranslationPipeline(config, stages=pipeline_stages),
        )
    )

    response = post_page(client)

    assert response.status_code == 200
    assert stages.releases == ["detection", "inpainter", "renderer"]


def test_default_cleanup_unloads_cached_detection_and_ocr_engines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed: list[str] = []

    class FakeEngine:
        def __init__(self, label: str) -> None:
            self.label = label

        def close(self) -> None:
            closed.append(self.label)

    monkeypatch.setattr(
        DetectionEngineFactory, "_engines", {"fake": FakeEngine("detection")}
    )
    monkeypatch.setattr(OCRFactory, "_engines", {"fake": FakeEngine("ocr")})
    config = make_config()
    stub = StubStages()
    defaults = PipelineStages.for_config(config)
    stages = replace(
        defaults,
        prepare_page=stub.prepare_page,
        recognize=stub.recognize,
        translate=stub.translate,
        erase=stub.erase,
        render=stub.render,
    )
    client = TestClient(
        create_app(config, pipeline=TranslationPipeline(config, stages=stages))
    )

    response = post_page(client)

    assert response.status_code == 200
    assert closed == ["detection", "ocr"]
    assert not DetectionEngineFactory._engines
    assert not OCRFactory._engines


def test_default_hooks_leave_no_model_resident_between_stages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Detection and OCR caches must be empty before the next stage starts."""
    closed: list[str] = []

    class FakeEngine:
        def __init__(self, label: str) -> None:
            self.label = label

        def close(self) -> None:
            closed.append(self.label)

    monkeypatch.setattr(
        DetectionEngineFactory, "_engines", {"fake": FakeEngine("detection")}
    )
    monkeypatch.setattr(OCRFactory, "_engines", {"fake": FakeEngine("ocr")})

    snapshots: list[tuple[str, bool, bool]] = []

    def snapshot(label: str) -> None:
        snapshots.append(
            (
                label,
                bool(DetectionEngineFactory._engines),
                bool(OCRFactory._engines),
            )
        )

    class ObservedStages(StubStages):
        def recognize(self, page, text_blocks, *, source_lang):
            snapshot("before_ocr")
            return super().recognize(page, text_blocks, source_lang=source_lang)

        def erase(self, page, text_blocks):
            snapshot("before_erase")
            return super().erase(page, text_blocks)

        def render(self, page, text_blocks, *, target_lang):
            snapshot("before_render")
            return super().render(page, text_blocks, target_lang=target_lang)

    config = make_config()
    stub = ObservedStages()
    stages = replace(
        PipelineStages.for_config(config),
        prepare_page=stub.prepare_page,
        recognize=stub.recognize,
        translate=stub.translate,
        erase=stub.erase,
        render=stub.render,
    )
    client = TestClient(
        create_app(config, pipeline=TranslationPipeline(config, stages=stages))
    )

    response = post_page(client)

    assert response.status_code == 200
    assert snapshots == [
        ("before_ocr", False, True),
        ("before_erase", False, False),
        ("before_render", False, False),
    ]
    assert closed == ["detection", "ocr"]


def test_translation_provider_is_closed_after_the_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    instances: list[object] = []

    class ClosingTranslator:
        def __init__(self, config: Config) -> None:
            self.closed = False
            self.extra_context: str | None = None
            instances.append(self)

        def translate(self, texts, *, source_lang, target_lang, extra_context=None):
            self.extra_context = extra_context
            return [f"Translated: {text}" for text in texts]

        def is_configured(self) -> bool:
            return True

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(
        "scanflow.translation.factory._resolve", lambda path: ClosingTranslator
    )
    config = make_config()
    stub = StubStages()
    defaults = PipelineStages.for_config(config)
    stages = replace(
        defaults,
        prepare_page=stub.prepare_page,
        recognize=stub.recognize,
        erase=stub.erase,
        render=stub.render,
    )
    client = TestClient(
        create_app(config, pipeline=TranslationPipeline(config, stages=stages))
    )

    response = post_page(client)

    assert response.status_code == 200
    assert len(instances) == 1
    translator = instances[0]
    assert getattr(translator, "closed") is True
    assert getattr(translator, "extra_context") == "a fantasy comic"

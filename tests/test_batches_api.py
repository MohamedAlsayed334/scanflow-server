"""Offline tests for v2.3 multi-Page and .zip/.cbz batch translation."""

from __future__ import annotations

import json
import threading
import time
import zipfile
from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from scanflow.app import create_app
from scanflow.batches import BatchManager
from scanflow.config import Config
from scanflow.pipeline.translation_pipeline import (
    NoTextDetectedError,
    TranslationRequest,
    TranslationResult,
)


def _png_bytes(color: str = "white") -> bytes:
    buf = BytesIO()
    Image.new("RGB", (80, 60), color).save(buf, format="PNG")
    return buf.getvalue()


def _zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _make_config(**overrides: object) -> Config:
    values: dict[str, object] = dict(
        model_dir=Path("models"),
        qt_qpa_platform="offscreen",
        translator_provider="scanflow.translation.stub.StubTranslator",
        openai_base_url="https://example.test/v1",
        openai_model="test-model",
        openai_api_key=None,
        request_timeout_seconds=10.0,
        max_upload_bytes=1024 * 1024,
        api_token=None,
        job_ttl_seconds=3600.0,
        max_queued_jobs=32,
        max_batch_pages=10,
        max_batch_bytes=5 * 1024 * 1024,
    )
    values.update(overrides)
    return Config(**values)


class _BatchStubPipeline:
    def __init__(
        self,
        *,
        fail_index: int | None = None,
        gate: threading.Event | None = None,
        started: threading.Event | None = None,
    ) -> None:
        self.fail_index = fail_index
        self.gate = gate
        self.started = started
        self.calls: list[TranslationRequest] = []

    def translate(self, request: TranslationRequest) -> TranslationResult:
        idx = len(self.calls)
        self.calls.append(request)
        if self.started is not None:
            self.started.set()
        if self.gate is not None:
            self.gate.wait(5.0)
        if self.fail_index is not None and idx == self.fail_index:
            raise NoTextDetectedError("no Text blocks detected on the Page")
        return TranslationResult(
            png_bytes=f"\x89PNG\r\n\x1a\npage-{idx}".encode("latin1"),
            detected_source_lang=request.source_lang or "ja",
            text_block_count=idx + 1,
        )


def _wait_batch(client: TestClient, batch_id: str, headers: dict[str, str] | None = None) -> dict:
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        res = client.get(f"/v2/batches/{batch_id}", headers=headers or {})
        assert res.status_code == 200
        body = res.json()
        if body["status"] in {"completed", "partial_failure", "failed", "cancelled"}:
            return body
        time.sleep(0.01)
    raise AssertionError(f"batch {batch_id} did not finish in time")


def test_batch_multi_file_upload_translates_sequentially_and_returns_zip() -> None:
    config = _make_config()
    pipeline = _BatchStubPipeline()
    manager = BatchManager(pipeline)
    app = create_app(config, pipeline=pipeline, batch_manager=manager)

    try:
        with TestClient(app) as client:
            submit = client.post(
                "/v2/batches",
                files=[
                    ("files", ("ch1_01.png", _png_bytes(), "image/png")),
                    ("files", ("ch1_02.png", _png_bytes("black"), "image/png")),
                ],
                data={"target_lang": "ar", "extra_context": "chapter 1"},
            )
            assert submit.status_code == 202
            payload = submit.json()
            assert payload["total_pages"] == 2
            batch_id = payload["batch_id"]

            status_body = _wait_batch(client, batch_id)
            assert status_body["status"] == "completed"
            assert status_body["completed_pages"] == 2
            assert status_body["failed_pages"] == 0
            assert len(pipeline.calls) == 2
            assert all(c.extra_context == "chapter 1" for c in pipeline.calls)

            res = client.get(f"/v2/batches/{batch_id}/result")
            assert res.status_code == 200
            assert res.headers["content-type"] == "application/zip"
            assert res.headers["X-Completed-Pages"] == "2"
            assert res.headers["X-Failed-Pages"] == "0"
            with zipfile.ZipFile(BytesIO(res.content)) as zf:
                names = set(zf.namelist())
                assert names == {"ch1_01.png", "ch1_02.png", "manifest.json"}
                manifest = json.loads(zf.read("manifest.json"))
                assert manifest["completed_pages"] == 2
    finally:
        manager.shutdown()


def test_batch_cbz_archive_natural_order_and_ignores_hidden_entries() -> None:
    archive = _zip_bytes(
        {
            "__MACOSX/._p1.png": b"junk",
            "chapter/page_10.png": _png_bytes(),
            "chapter/page_2.png": _png_bytes(),
            "notes.txt": b"readme",
        }
    )
    config = _make_config()
    pipeline = _BatchStubPipeline()
    manager = BatchManager(pipeline)
    app = create_app(config, pipeline=pipeline, batch_manager=manager)

    try:
        with TestClient(app) as client:
            submit = client.post(
                "/v2/batches",
                files={"archive": ("chapter.cbz", archive, "application/zip")},
                data={"target_lang": "en", "output_format": "cbz"},
            )
            assert submit.status_code == 202
            batch_id = submit.json()["batch_id"]

            status_body = _wait_batch(client, batch_id)
            assert status_body["status"] == "completed"
            assert [p["filename"] for p in status_body["pages"]] == ["page_2.png", "page_10.png"]

            res = client.get(f"/v2/batches/{batch_id}/result")
            assert res.status_code == 200
            assert 'filename="translated.cbz"' in res.headers["content-disposition"]
    finally:
        manager.shutdown()


def test_batch_isolates_per_page_failure_and_supports_fail_fast() -> None:
    # Isolate mode (default) keeps completed Pages and returns partial_failure archive.
    pipeline = _BatchStubPipeline(fail_index=1)
    manager = BatchManager(pipeline)
    app = create_app(_make_config(), pipeline=pipeline, batch_manager=manager)
    try:
        with TestClient(app) as client:
            submit = client.post(
                "/v2/batches",
                files=[
                    ("files", ("p1.png", _png_bytes(), "image/png")),
                    ("files", ("p2.png", _png_bytes(), "image/png")),
                    ("files", ("p3.png", _png_bytes(), "image/png")),
                ],
                data={"target_lang": "en"},
            )
            batch_id = submit.json()["batch_id"]
            status_body = _wait_batch(client, batch_id)
            assert status_body["status"] == "partial_failure"
            assert status_body["completed_pages"] == 2
            assert status_body["failed_pages"] == 1
            assert [p["status"] for p in status_body["pages"]] == [
                "completed",
                "failed",
                "completed",
            ]

            res = client.get(f"/v2/batches/{batch_id}/result")
            assert res.status_code == 200
            assert res.headers["X-Completed-Pages"] == "2"
            assert res.headers["X-Failed-Pages"] == "1"
            with zipfile.ZipFile(BytesIO(res.content)) as zf:
                assert set(zf.namelist()) == {"p1.png", "p3.png", "manifest.json"}
    finally:
        manager.shutdown()

    # fail_fast=true stops after failure and skips remaining Pages.
    ff_pipeline = _BatchStubPipeline(fail_index=1)
    ff_manager = BatchManager(ff_pipeline)
    ff_app = create_app(_make_config(), pipeline=ff_pipeline, batch_manager=ff_manager)
    try:
        with TestClient(ff_app) as client:
            submit = client.post(
                "/v2/batches",
                files=[
                    ("files", ("p1.png", _png_bytes(), "image/png")),
                    ("files", ("p2.png", _png_bytes(), "image/png")),
                    ("files", ("p3.png", _png_bytes(), "image/png")),
                ],
                data={"target_lang": "en", "fail_fast": "true"},
            )
            batch_id = submit.json()["batch_id"]
            status_body = _wait_batch(client, batch_id)
            assert status_body["status"] == "failed"
            assert [p["status"] for p in status_body["pages"]] == [
                "completed",
                "failed",
                "skipped",
            ]
            assert len(ff_pipeline.calls) == 2
            assert client.get(f"/v2/batches/{batch_id}/result").status_code == 422
    finally:
        ff_manager.shutdown()


def test_batch_rejects_invalid_inputs_enforces_token_and_cancels() -> None:
    started = threading.Event()
    gate = threading.Event()
    pipeline = _BatchStubPipeline(gate=gate, started=started)
    manager = BatchManager(pipeline)
    app = create_app(_make_config(api_token="secret"), pipeline=pipeline, batch_manager=manager)

    try:
        with TestClient(app) as client:
            assert (
                client.post(
                    "/v2/batches",
                    files={"archive": ("a.zip", b"not-a-zip", "application/zip")},
                    data={"target_lang": "en"},
                ).status_code
                == 401
            )

            headers = {"Authorization": "Bearer secret"}
            assert (
                client.post(
                    "/v2/batches",
                    files={"archive": ("a.zip", b"not-a-zip", "application/zip")},
                    data={"target_lang": "en"},
                    headers=headers,
                ).status_code
                == 400
            )
            traversal = _zip_bytes({"../evil.png": _png_bytes()})
            assert (
                client.post(
                    "/v2/batches",
                    files={"archive": ("evil.zip", traversal, "application/zip")},
                    data={"target_lang": "en"},
                    headers=headers,
                ).status_code
                == 400
            )

            first = client.post(
                "/v2/batches",
                files=[("files", ("p1.png", _png_bytes(), "image/png"))],
                data={"target_lang": "en"},
                headers=headers,
            )
            first_id = first.json()["batch_id"]
            assert started.wait(2.0)
            assert client.get(f"/v2/batches/{first_id}/result", headers=headers).status_code == 409

            second = client.post(
                "/v2/batches",
                files=[("files", ("p2.png", _png_bytes(), "image/png"))],
                data={"target_lang": "en"},
                headers=headers,
            )
            second_id = second.json()["batch_id"]
            cancelled = client.delete(f"/v2/batches/{second_id}", headers=headers)
            assert cancelled.status_code == 200
            assert cancelled.json()["status"] == "cancelled"

            gate.set()
            assert _wait_batch(client, first_id, headers=headers)["status"] == "completed"
    finally:
        gate.set()
        manager.shutdown()

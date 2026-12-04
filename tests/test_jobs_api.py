"""Offline tests for the v2 async job queue API."""

from __future__ import annotations

import threading
import time
from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from scanflow.app import create_app
from scanflow.config import Config
from scanflow.jobs import JobManager
from scanflow.pipeline.translation_pipeline import (
    NoTextDetectedError,
    TranslationFailedError,
    TranslationRequest,
    TranslationResult,
)


def _png_bytes() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (120, 80), "white").save(buf, format="PNG")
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
    )
    values.update(overrides)
    return Config(**values)


class _StubPipeline:
    def __init__(
        self,
        *,
        error: Exception | None = None,
        gate: threading.Event | None = None,
        started: threading.Event | None = None,
    ) -> None:
        self.error = error
        self.gate = gate
        self.started = started
        self.calls: list[TranslationRequest] = []

    def translate(self, request: TranslationRequest) -> TranslationResult:
        self.calls.append(request)
        if self.started is not None:
            self.started.set()
        if self.gate is not None:
            self.gate.wait(5.0)
        if self.error is not None:
            raise self.error
        return TranslationResult(
            png_bytes=b"\x89PNG\r\n\x1a\nasync-job-png",
            detected_source_lang=request.source_lang or "ja",
            text_block_count=2,
        )


def _wait_for_terminal_status(
    client: TestClient, job_id: str, headers: dict[str, str] | None = None
) -> dict:
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        res = client.get(f"/v2/jobs/{job_id}", headers=headers or {})
        assert res.status_code == 200
        body = res.json()
        if body["status"] in {"completed", "failed", "cancelled"}:
            return body
        time.sleep(0.01)
    raise AssertionError(f"job {job_id} did not finish in time")


def test_async_job_submit_poll_and_fetch_result() -> None:
    config = _make_config()
    pipeline = _StubPipeline()
    manager = JobManager(pipeline)
    app = create_app(config, pipeline=pipeline, job_manager=manager)

    try:
        with TestClient(app) as client:
            submit = client.post(
                "/v2/jobs",
                files={"file": ("page.png", _png_bytes(), "image/png")},
                data={"target_lang": "ar", "source_lang": "en", "extra_context": "ctx"},
            )
            assert submit.status_code == 202
            payload = submit.json()
            assert payload["status"] == "queued"
            job_id = payload["job_id"]
            assert payload["status_url"] == f"/v2/jobs/{job_id}"
            assert payload["result_url"] == f"/v2/jobs/{job_id}/result"

            status_body = _wait_for_terminal_status(client, job_id)
            assert status_body["status"] == "completed"
            assert status_body["detected_source_lang"] == "en"
            assert status_body["text_block_count"] == 2
            assert status_body["result_url"] == f"/v2/jobs/{job_id}/result"

            result = client.get(f"/v2/jobs/{job_id}/result")
            assert result.status_code == 200
            assert result.headers["content-type"] == "image/png"
            assert result.headers["X-Detected-Source-Lang"] == "en"
            assert result.headers["X-Text-Block-Count"] == "2"
            assert result.content == b"\x89PNG\r\n\x1a\nasync-job-png"
    finally:
        manager.shutdown()


def test_async_jobs_enforce_api_token_when_configured() -> None:
    config = _make_config(api_token="top-secret")
    pipeline = _StubPipeline()
    manager = JobManager(pipeline)
    app = create_app(config, pipeline=pipeline, job_manager=manager)

    try:
        with TestClient(app) as client:
            unauth = client.post(
                "/v2/jobs",
                files={"file": ("page.png", _png_bytes(), "image/png")},
                data={"target_lang": "en"},
            )
            assert unauth.status_code == 401
            assert client.get("/v2/jobs/missing").status_code == 401
            assert client.get("/v2/jobs/missing/result").status_code == 401
            assert client.delete("/v2/jobs/missing").status_code == 401

            headers = {"Authorization": "Bearer top-secret"}
            submit = client.post(
                "/v2/jobs",
                files={"file": ("page.png", _png_bytes(), "image/png")},
                data={"target_lang": "en"},
                headers=headers,
            )
            assert submit.status_code == 202
            job_id = submit.json()["job_id"]
            _wait_for_terminal_status(client, job_id, headers=headers)
            assert client.get(f"/v2/jobs/{job_id}/result", headers=headers).status_code == 200
    finally:
        manager.shutdown()


def test_async_job_result_returns_409_while_running_and_allows_cancel_queued() -> None:
    started = threading.Event()
    gate = threading.Event()
    config = _make_config()
    pipeline = _StubPipeline(gate=gate, started=started)
    manager = JobManager(pipeline)
    app = create_app(config, pipeline=pipeline, job_manager=manager)

    try:
        with TestClient(app) as client:
            first = client.post(
                "/v2/jobs",
                files={"file": ("page.png", _png_bytes(), "image/png")},
                data={"target_lang": "en"},
            )
            first_id = first.json()["job_id"]
            assert started.wait(2.0)

            assert client.get(f"/v2/jobs/{first_id}/result").status_code == 409

            second = client.post(
                "/v2/jobs",
                files={"file": ("page.png", _png_bytes(), "image/png")},
                data={"target_lang": "ar"},
            )
            second_id = second.json()["job_id"]
            cancelled = client.delete(f"/v2/jobs/{second_id}")
            assert cancelled.status_code == 200
            assert cancelled.json() == {"job_id": second_id, "status": "cancelled"}
            assert client.get(f"/v2/jobs/{second_id}/result").status_code == 409

            gate.set()
            assert _wait_for_terminal_status(client, first_id)["status"] == "completed"
            # Delete completed job
            deleted = client.delete(f"/v2/jobs/{first_id}")
            assert deleted.status_code == 200
            assert client.get(f"/v2/jobs/{first_id}").status_code == 404
            assert len(pipeline.calls) == 1
    finally:
        gate.set()
        manager.shutdown()


def test_async_job_propagates_pipeline_error_status_codes() -> None:
    for exc, expected_code in (
        (NoTextDetectedError("no Text blocks detected on the Page"), 422),
        (TranslationFailedError("provider down"), 504),
    ):
        config = _make_config()
        manager = JobManager(_StubPipeline(error=exc))
        app = create_app(config, job_manager=manager)
        try:
            with TestClient(app) as client:
                submit = client.post(
                    "/v2/jobs",
                    files={"file": ("page.png", _png_bytes(), "image/png")},
                    data={"target_lang": "en"},
                )
                job_id = submit.json()["job_id"]
                status_body = _wait_for_terminal_status(client, job_id)
                assert status_body["status"] == "failed"
                result = client.get(f"/v2/jobs/{job_id}/result")
                assert result.status_code == expected_code
        finally:
            manager.shutdown()


def test_async_job_queue_full_returns_503_and_invalid_returns_400() -> None:
    started = threading.Event()
    gate = threading.Event()
    config = _make_config(max_queued_jobs=1)
    manager = JobManager(_StubPipeline(gate=gate, started=started), max_queued_jobs=1)
    app = create_app(config, job_manager=manager)

    try:
        with TestClient(app) as client:
            assert (
                client.post(
                    "/v2/jobs",
                    files={"file": ("page.png", b"bad", "image/png")},
                    data={"target_lang": "en"},
                ).status_code
                == 400
            )
            assert client.get("/v2/jobs/unknown").status_code == 404
            assert client.get("/v2/jobs/unknown/result").status_code == 404
            assert client.delete("/v2/jobs/unknown").status_code == 404

            first = client.post(
                "/v2/jobs",
                files={"file": ("page.png", _png_bytes(), "image/png")},
                data={"target_lang": "en"},
            )
            assert first.status_code == 202
            assert started.wait(2.0)

            second = client.post(
                "/v2/jobs",
                files={"file": ("page.png", _png_bytes(), "image/png")},
                data={"target_lang": "en"},
            )
            assert second.status_code == 503
    finally:
        gate.set()
        manager.shutdown()


def test_async_job_ttl_expires_finished_jobs() -> None:
    config = _make_config(job_ttl_seconds=0.02)
    manager = JobManager(_StubPipeline(), job_ttl_seconds=0.02)
    app = create_app(config, job_manager=manager)

    try:
        with TestClient(app) as client:
            submit = client.post(
                "/v2/jobs",
                files={"file": ("page.png", _png_bytes(), "image/png")},
                data={"target_lang": "en"},
            )
            job_id = submit.json()["job_id"]
            assert _wait_for_terminal_status(client, job_id)["status"] == "completed"
            time.sleep(0.05)
            assert client.get(f"/v2/jobs/{job_id}").status_code == 404
    finally:
        manager.shutdown()

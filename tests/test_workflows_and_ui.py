"""Tests for the workflow runner, queue list endpoints, and modular Admin UI routes."""

from __future__ import annotations

import io
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import httpx
import numpy as np
from fastapi.testclient import TestClient
from PIL import Image

from scanflow.app import create_app
from scanflow.config import Config
from scanflow.detection.page_detection import PreparedPage
from scanflow.pipeline.translation_pipeline import PipelineStages, TranslationPipeline
from scanflow.utils.textblock import TextBlock
from scanflow.workflows import WorkflowManager


def _png_bytes(color: str = "white") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (80, 60), color).save(buf, format="PNG")
    return buf.getvalue()


def _make_stub_pipeline(config: Config) -> TranslationPipeline:
    page = np.full((60, 80, 3), 255, dtype=np.uint8)
    stages = PipelineStages(
        prepare_page=lambda data, *, source_lang, max_upload_bytes: PreparedPage(
            page=page,
            text_blocks=[TextBlock(text_bbox=np.array([10, 10, 70, 40]), source_lang="en")],
            source_lang="en",
        ),
        recognize=lambda p, blks, *, source_lang: [setattr(b, "text", "Hello") or b for b in blks],
        translate=lambda texts, **kw: ["مرحبا" for _ in texts],
        erase=lambda p, blks: p,
        render=lambda p, blks, **kw: SimpleNamespace(
            png_bytes=_png_bytes("lightgray"),
            text_block_count=1,
            font_family="Noto Naskh Arabic",
        ),
        cleanup=lambda: None,
    )
    return TranslationPipeline(config, stages=stages)


def _make_config(tmp_path: Path, *, allow_commands: bool = False) -> Config:
    return Config(
        model_dir=tmp_path / "models",
        qt_qpa_platform="offscreen",
        translator_provider="scanflow.translation.stub.StubTranslator",
        openai_base_url="https://example.test/v1",
        openai_model="stub",
        openai_api_key=None,
        request_timeout_seconds=10.0,
        max_upload_bytes=1024 * 1024,
        workflow_data_dir=tmp_path / "workflows",
        workflow_allow_commands=allow_commands,
    )


def _wait_for_run(client: TestClient, run_id: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get(f"/v2/workflows/runs/{run_id}").json()
        if body["status"] in {"completed", "partial_failure", "failed", "cancelled"}:
            return body
        time.sleep(0.05)
    raise AssertionError(f"workflow run {run_id} did not finish in time")


def test_workflow_local_dir_to_local_dir_and_archive(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    inbox = cfg.workflow_data_dir / "inbox" / "ch1"
    inbox.mkdir(parents=True)
    (inbox / "page_002.png").write_bytes(_png_bytes())
    (inbox / "page_001.png").write_bytes(_png_bytes())

    app = create_app(cfg, pipeline=_make_stub_pipeline(cfg))
    with TestClient(app) as client:
        # 1. Save workflow outputting to local_dir
        create_res = client.post(
            "/v2/workflows",
            json={
                "name": "Local Ch1",
                "source_type": "local_dir",
                "source_config": {"path": "inbox/ch1"},
                "destination_type": "local_dir",
                "destination_config": {"path": "output/ch1"},
                "pipeline_config": {"target_lang": "ar", "inpaint_model": "aot"},
            },
        )
        assert create_res.status_code == 201
        wf_id = create_res.json()["workflow_id"]

        run_res = client.post(f"/v2/workflows/{wf_id}/run")
        assert run_res.status_code == 202
        finished = _wait_for_run(client, run_res.json()["run_id"])
        assert finished["status"] == "completed"
        assert finished["completed_pages"] == 2
        assert [p["filename"] for p in finished["pages"]] == ["page_001.png", "page_002.png"]

        out_dir = cfg.workflow_data_dir / "output" / "ch1"
        assert (out_dir / "page_001.png").is_file()
        assert (out_dir / "page_002.png").is_file()
        assert (out_dir / "manifest.json").is_file()

        # 2. Save workflow outputting to cbz archive
        arch_res = client.post(
            "/v2/workflows",
            json={
                "name": "Archive Ch1",
                "source_type": "local_dir",
                "source_config": {"path": "inbox/ch1"},
                "destination_type": "archive",
                "destination_config": {"format": "cbz"},
                "pipeline_config": {"target_lang": "ar"},
            },
        )
        assert arch_res.status_code == 201
        run2 = client.post(f"/v2/workflows/{arch_res.json()['workflow_id']}/run").json()
        finished2 = _wait_for_run(client, run2["run_id"])
        assert finished2["status"] == "completed"
        assert finished2["result_url"]

        dl = client.get(finished2["result_url"])
        assert dl.status_code == 200
        with zipfile.ZipFile(io.BytesIO(dl.content)) as zf:
            assert set(zf.namelist()) == {"page_001.png", "page_002.png", "manifest.json"}


def test_workflow_rejects_path_escape_and_disabled_commands(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path, allow_commands=False)
    app = create_app(cfg, pipeline=_make_stub_pipeline(cfg))

    with TestClient(app) as client:
        escape_res = client.post(
            "/v2/workflows",
            json={
                "name": "Bad Path",
                "source_type": "local_dir",
                "source_config": {"path": "../../etc"},
                "destination_type": "archive",
                "destination_config": {"format": "zip"},
                "pipeline_config": {"target_lang": "ar"},
            },
        )
        assert escape_res.status_code == 400

        cmd_res = client.post(
            "/v2/workflows",
            json={
                "name": "Blocked Command",
                "source_type": "command",
                "source_config": {"command": "echo hi"},
                "destination_type": "archive",
                "destination_config": {"format": "zip"},
                "pipeline_config": {"target_lang": "ar"},
            },
        )
        assert cmd_res.status_code == 400


def test_workflow_url_list_source_and_webhook_destination(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    posted: list[tuple[str, bytes, dict[str, str]]] = []
    sample_png = _png_bytes()

    def transport_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, content=sample_png, headers={"Content-Type": "image/png"})
        posted.append((str(request.url), request.content, dict(request.headers)))
        return httpx.Response(200, json={"ok": True})

    manager = WorkflowManager(
        _make_stub_pipeline(cfg),
        data_dir=cfg.workflow_data_dir,
        max_upload_bytes=cfg.max_upload_bytes,
        http_client_factory=lambda: httpx.Client(transport=httpx.MockTransport(transport_handler)),
    )
    app = create_app(cfg, pipeline=_make_stub_pipeline(cfg), workflow_manager=manager)

    with TestClient(app) as client:
        wf = client.post(
            "/v2/workflows",
            json={
                "name": "URL to Webhook",
                "source_type": "url_list",
                "source_config": {"urls": ["https://images.example/01.png"]},
                "destination_type": "webhook",
                "destination_config": {"url": "https://sink.example/upload"},
                "pipeline_config": {"target_lang": "ar"},
            },
        )
        assert wf.status_code == 201
        run = client.post(f"/v2/workflows/{wf.json()['workflow_id']}/run").json()
        finished = _wait_for_run(client, run["run_id"])
        assert finished["status"] == "completed"
        assert len(posted) == 1
        assert posted[0][0] == "https://sink.example/upload"


def test_queue_list_and_modular_admin_ui_routes(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    app = create_app(cfg, pipeline=_make_stub_pipeline(cfg))

    with TestClient(app) as client:
        assert client.get("/v2/jobs").json() == {"jobs": []}
        assert client.get("/v2/batches").json() == {"batches": []}

        for route in ("/admin", "/admin/studio", "/admin/workflows", "/admin/queue"):
            res = client.get(route)
            assert res.status_code == 200
            assert "/static/app.js" in res.text

        for asset in (
            "/static/app.js",
            "/static/js/core.js",
            "/static/js/studio.js",
            "/static/js/queue.js",
            "/static/js/workflows.js",
            "/static/js/endpoints.js",
            "/static/js/diagnostics.js",
            "/static/js/integration.js",
            "/static/js/settings.js",
        ):
            assert client.get(asset).status_code == 200

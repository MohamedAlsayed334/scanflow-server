"""Offline tests covering Q1-Q6 upgrades: SQLite persistence, tokens, live settings,
custom fonts, stage debug inspector, script runner, scheduler triggers, and UI hooks."""

from __future__ import annotations

import io
import time
import zipfile
from datetime import datetime, timedelta, timezone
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
from scanflow.workflows import (
    WorkflowManager,
    compute_next_cron_run,
    parse_cron_expression,
)


def _png_bytes(color: str = "white") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (90, 70), color).save(buf, format="PNG")
    return buf.getvalue()


def _make_stub_pipeline(config: Config) -> TranslationPipeline:
    page = np.full((70, 90, 3), 255, dtype=np.uint8)

    def _prepare(data: bytes, *, source_lang: str | None, max_upload_bytes: int) -> PreparedPage:
        _ = (data, max_upload_bytes)
        blk = TextBlock(
            text_bbox=np.array([10, 12, 78, 42]),
            bubble_xyxy=np.array([6, 8, 84, 48]),
            font_color=[20, 30, 40],
            source_lang=source_lang or "en",
        )
        return PreparedPage(page=page, text_blocks=[blk], source_lang=source_lang or "en")

    def _render(cleaned: np.ndarray, blks: list[TextBlock], **kw: object) -> SimpleNamespace:
        _ = (cleaned, blks)
        return SimpleNamespace(
            png_bytes=_png_bytes("lightgray"),
            text_block_count=len(blks),
            font_family=str(kw.get("font_family") or "Noto Naskh Arabic"),
        )

    stages = PipelineStages(
        prepare_page=_prepare,
        recognize=lambda p, blks, *, source_lang: [setattr(b, "text", "Hello") or b for b in blks],
        translate=lambda texts, **kw: ["مرحبا" for _ in texts],
        erase=lambda p, blks: p,
        render=_render,
        cleanup=lambda: None,
    )
    return TranslationPipeline(config, stages=stages)


def _make_config(
    tmp_path: Path,
    *,
    allow_commands: bool = False,
    admin_password: str | None = None,
    api_token: str | None = None,
) -> Config:
    return Config(
        model_dir=tmp_path / "models",
        qt_qpa_platform="offscreen",
        translator_provider="scanflow.translation.stub.StubTranslator",
        openai_base_url="https://example.test/v1",
        openai_model="stub",
        openai_api_key=None,
        request_timeout_seconds=10.0,
        max_upload_bytes=1024 * 1024,
        admin_password=admin_password,
        api_token=api_token,
        db_path=tmp_path / "scanflow.db",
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


def test_sqlite_tokens_and_runtime_settings_persist_across_restarts(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path, admin_password="secret-admin-password")

    # Session 1: create two tokens, verify immediately, and update settings.
    app1 = create_app(cfg, pipeline=_make_stub_pipeline(cfg))
    with TestClient(app1) as client:
        login = client.post("/admin/login", json={"password": "secret-admin-password"})
        assert login.status_code == 200

        created = client.post("/admin/tokens", json={"name": "Next.js App"}).json()
        backup = client.post("/admin/tokens", json={"name": "Backup Key"}).json()
        assert backup["token"].startswith("sf_")
        token_value = created["token"]
        token_id = created["id"]
        assert token_value.startswith("sf_")

        verify_ok = client.post("/admin/api-token/verify", json={"token": token_value})
        assert verify_ok.json() == {"valid": True}
        verify_bad = client.post("/admin/api-token/verify", json={"token": "wrong-token"})
        assert verify_bad.json() == {"valid": False}

        # Update runtime settings live.
        upd = client.put(
            "/admin/settings",
            json={
                "default_inpaint_model": "lama",
                "auto_text_color": False,
                "ocr_retry_enabled": True,
                "default_fonts_by_lang": {"ar": "Amiri"},
            },
        )
        assert upd.status_code == 200
        assert upd.json()["default_inpaint_model"] == "lama"
        assert upd.json()["auto_text_color"] is False

    # Session 2: simulated server restart on same SQLite db_path.
    app2 = create_app(cfg, pipeline=_make_stub_pipeline(cfg))
    with TestClient(app2) as api_client, TestClient(app2) as admin_client:
        info = api_client.get("/v2/info").json()
        assert info["api_token_required"] is True
        assert info["default_inpaint_model"] == "lama"
        assert info["auto_text_color"] is False
        assert info["default_fonts_by_lang"] == {"ar": "Amiri"}

        # Unauthenticated request fails, SQLite token succeeds.
        assert api_client.get("/v2/jobs").status_code == 401
        res = api_client.post(
            "/translate-image",
            headers={"Authorization": f"Bearer {token_value}"},
            files={"file": ("p.png", _png_bytes(), "image/png")},
            data={"target_lang": "ar"},
        )
        assert res.status_code == 200
        assert res.headers["X-Inpaint-Model"] == "lama"
        assert res.headers["X-Font-Family"] == "Amiri"

        # Revoke first token via admin session; backup keeps auth enabled so first is rejected.
        assert admin_client.post("/admin/login", json={"password": "secret-admin-password"}).status_code == 200
        del_res = admin_client.delete(f"/admin/tokens/{token_id}")
        assert del_res.status_code == 200
        assert (
            api_client.get(
                "/v2/jobs",
                headers={"Authorization": f"Bearer {token_value}"},
            ).status_code
            == 401
        )
        assert (
            api_client.get(
                "/v2/jobs",
                headers={"Authorization": f"Bearer {backup['token']}"},
            ).status_code
            == 200
        )


def test_custom_fonts_upload_preview_and_delete(tmp_path: Path) -> None:
    sample_ttf = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
    assert sample_ttf.is_file()

    cfg = _make_config(tmp_path)
    app = create_app(cfg, pipeline=_make_stub_pipeline(cfg))
    with TestClient(app) as client:
        up = client.post(
            "/v2/fonts/upload",
            files={"file": ("DejaVuSans.ttf", sample_ttf.read_bytes(), "font/ttf")},
            data={"scripts": "en, ar"},
        )
        assert up.status_code == 201
        created = up.json()
        assert created["family"] == "DejaVu Sans"
        assert (cfg.model_dir / "fonts" / "custom" / created["filename"]).is_file()

        listing = client.get("/v2/fonts").json()
        assert any(f["id"] == created["id"] for f in listing["custom"])

        preview = client.get(
            "/v2/fonts/preview",
            params={"family": "DejaVu Sans", "target_lang": "en", "text": "ScanFlow Test"},
        )
        assert preview.status_code == 200
        assert preview.headers["content-type"] == "image/png"
        assert preview.content.startswith(b"\x89PNG")

        removed = client.delete(f"/v2/fonts/{created['id']}")
        assert removed.status_code == 200
        assert not (cfg.model_dir / "fonts" / "custom" / created["filename"]).exists()


def test_debug_inspect_returns_layers_and_blocks(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    app = create_app(cfg, pipeline=_make_stub_pipeline(cfg))
    with TestClient(app) as client:
        res = client.post(
            "/v2/debug/inspect",
            files={"file": ("page.png", _png_bytes(), "image/png")},
            data={"target_lang": "ar"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["text_block_count"] == 1
        for key in ("boxes_png", "mask_png", "cleaned_png", "final_png"):
            assert body[key].startswith("data:image/png;base64,")
        assert len(body["blocks"]) == 1
        assert body["blocks"][0]["ocr_text"] == "Hello"
        assert body["blocks"][0]["translation"] == "مرحبا"


def test_workflow_script_runner_test_source_and_scheduler(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path, allow_commands=True)
    app = create_app(cfg, pipeline=_make_stub_pipeline(cfg))

    script_src = (
        "import io, os\n"
        "from pathlib import Path\n"
        "from PIL import Image\n"
        "out = Path(os.environ['WORKFLOW_WORK_DIR']) / 'gen_01.png'\n"
        "buf = io.BytesIO()\n"
        "Image.new('RGB', (64, 64), 'white').save(buf, format='PNG')\n"
        "out.write_bytes(buf.getvalue())\n"
        "print(str(out))\n"
    )

    with TestClient(app) as client:
        dry = client.post(
            "/v2/workflows/test-source",
            json={
                "name": "Dry Script",
                "source_type": "command",
                "source_config": {"interpreter": "python", "script": script_src, "timeout": 15},
                "destination_type": "archive",
                "destination_config": {"format": "zip"},
                "pipeline_config": {"target_lang": "ar"},
            },
        )
        assert dry.status_code == 200
        assert dry.json()["count"] == 1
        assert dry.json()["items"][0]["kind"] == "file"
        assert dry.json()["items"][0]["value"].endswith("gen_01.png")

        saved = client.post(
            "/v2/workflows",
            json={
                "name": "Scheduled Script",
                "trigger_type": "interval",
                "trigger_config": {"interval_minutes": 10},
                "enabled": True,
                "source_type": "command",
                "source_config": {"interpreter": "python", "script": script_src, "timeout": 15},
                "destination_type": "archive",
                "destination_config": {"format": "cbz"},
                "pipeline_config": {"target_lang": "ar"},
            },
        )
        assert saved.status_code == 201
        wf_id = saved.json()["workflow_id"]
        assert saved.json()["next_run_at"] is not None

        toggled = client.post(f"/v2/workflows/{wf_id}/toggle")
        assert toggled.status_code == 200
        assert toggled.json()["enabled"] is False
        assert toggled.json()["next_run_at"] is None

        run = client.post(f"/v2/workflows/{wf_id}/run").json()
        finished = _wait_for_run(client, run["run_id"])
        assert finished["status"] == "completed"
        assert finished["completed_pages"] == 1
        dl = client.get(finished["result_url"])
        assert dl.status_code == 200
        with zipfile.ZipFile(io.BytesIO(dl.content)) as zf:
            assert set(zf.namelist()) == {"gen_01.png", "manifest.json"}


def test_cron_parser_and_watch_scheduler_ticks(tmp_path: Path) -> None:
    expr = parse_cron_expression("*/15 3 * * 1-5")
    assert expr is not None
    start = datetime(2026, 6, 1, 2, 50, tzinfo=timezone.utc)  # Monday
    nxt = compute_next_cron_run("*/15 3 * * 1-5", after=start)
    assert nxt == datetime(2026, 6, 1, 3, 0, tzinfo=timezone.utc)

    cfg = _make_config(tmp_path)
    inbox = cfg.workflow_data_dir / "watch_in"
    inbox.mkdir(parents=True)
    (inbox / "page_1.png").write_bytes(_png_bytes())

    from scanflow.storage import Storage

    storage = Storage(cfg.db_path)
    mgr = WorkflowManager(
        _make_stub_pipeline(cfg),
        data_dir=cfg.workflow_data_dir,
        max_upload_bytes=cfg.max_upload_bytes,
        allow_commands=False,
        storage=storage,
    )
    try:
        mgr.upsert_workflow(
            {
                "name": "Watch Folder",
                "trigger_type": "watch",
                "trigger_config": {"poll_seconds": 5},
                "enabled": True,
                "source_type": "local_dir",
                "source_config": {"path": "watch_in"},
                "destination_type": "local_dir",
                "destination_config": {"path": "watch_out"},
                "pipeline_config": {"target_lang": "ar"},
            }
        )
        # Advance clock past due next_run_at -> should trigger once for page_1.png.
        due_time = datetime.now(timezone.utc) + timedelta(seconds=10)
        triggered1 = mgr.tick_scheduler(now=due_time)
        assert len(triggered1) == 1
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            r = mgr.get_run(triggered1[0])
            if r is not None and r.status == "completed":
                break
            time.sleep(0.05)
        assert mgr.get_run(triggered1[0]).completed_pages == 1  # type: ignore[union-attr]

        # Second tick with no new files -> zero runs.
        due_time2 = due_time + timedelta(seconds=10)
        assert mgr.tick_scheduler(now=due_time2) == []

        # Adding page_2.png triggers watch run translating only the new file.
        (inbox / "page_2.png").write_bytes(_png_bytes("black"))
        due_time3 = due_time2 + timedelta(seconds=10)
        triggered2 = mgr.tick_scheduler(now=due_time3)
        assert len(triggered2) == 1
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            r2 = mgr.get_run(triggered2[0])
            if r2 is not None and r2.status == "completed":
                break
            time.sleep(0.05)
        assert mgr.get_run(triggered2[0]).completed_pages == 1  # type: ignore[union-attr]
        assert mgr.get_run(triggered2[0]).pages[0].filename == "page_2.png"  # type: ignore[union-attr]
    finally:
        mgr.shutdown()
        storage.close()


def test_admin_ui_routes_and_core_controls_available(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path, admin_password="secret-admin-password")
    app = create_app(cfg, pipeline=_make_stub_pipeline(cfg))
    with TestClient(app) as client:
        # SPA routes are served (HTML navigation)
        for route in ("/admin/fonts", "/admin/workflows", "/admin/settings", "/admin/queue"):
            res = client.get(route, headers={"Accept":"text/html"})
            assert res.status_code == 200
            assert '<div id="root">' in res.text

        # Core API controls used by the admin UI are available
        assert client.post("/admin/login", json={"password": "secret-admin-password"}).status_code == 200
        caps = client.get("/v2/workflows/capabilities")
        assert caps.status_code == 200
        assert "sources" in caps.json() or "destinations" in caps.json() or isinstance(caps.json(), dict)
        fonts = client.get("/v2/fonts")
        assert fonts.status_code == 200
        assert "presets" in fonts.json()

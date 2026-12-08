from __future__ import annotations

import threading
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .api.routers import admin, batches, fonts, health, jobs, translate, workflows
from .api.runtime import Runtime
from .batches import BatchManager
from .config import Config
from .jobs import JobManager
from .pipeline.translation_pipeline import TranslationPipeline
from .storage import Storage
from .workflows import WorkflowManager

_PUBLIC_DIR_CANDIDATES = (
    Path(__file__).resolve().parents[2] / "web" / "dist",
    Path(__file__).resolve().parents[2] / "public",
    Path.cwd() / "web" / "dist",
    Path.cwd() / "public",
)


def _resolve_public_dir() -> Path | None:
    for candidate in _PUBLIC_DIR_CANDIDATES:
        if (candidate / "index.html").is_file():
            return candidate
    return None


def create_app(
    config: Config | None = None,
    *,
    pipeline: TranslationPipeline | None = None,
    job_manager: JobManager | None = None,
    batch_manager: BatchManager | None = None,
    workflow_manager: WorkflowManager | None = None,
) -> FastAPI:
    """Build the FastAPI application for the scanflow-server API."""
    settings = config or Config.from_env()
    active_pipeline = pipeline or TranslationPipeline(config=settings)
    storage = Storage(db_path=settings.db_path)
    pipeline_lock = threading.Lock()
    active_jobs = job_manager or JobManager(
        active_pipeline,
        max_queued_jobs=settings.max_queued_jobs,
        job_ttl_seconds=settings.job_ttl_seconds,
        pipeline_lock=pipeline_lock,
        storage=storage,
    )
    active_batches = batch_manager or BatchManager(
        active_pipeline,
        max_queued_batches=settings.max_queued_jobs,
        batch_ttl_seconds=settings.job_ttl_seconds,
        pipeline_lock=pipeline_lock,
        storage=storage,
    )
    active_workflows = workflow_manager or WorkflowManager(
        active_pipeline,
        data_dir=settings.workflow_data_dir,
        max_upload_bytes=settings.max_upload_bytes,
        max_batch_pages=settings.max_batch_pages,
        allow_commands=settings.workflow_allow_commands,
        max_queued_runs=settings.max_queued_jobs,
        run_ttl_seconds=settings.job_ttl_seconds,
        pipeline_lock=pipeline_lock,
        storage=storage,
    )

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        active_workflows.start_scheduler()
        try:
            yield
        finally:
            active_workflows.shutdown()
            with suppress(Exception):
                storage.close()
            with suppress(Exception):
                active_jobs.shutdown()
            with suppress(Exception):
                active_batches.shutdown()
            with suppress(Exception):
                close = getattr(active_pipeline, "close", None)
                if callable(close):
                    close()

    app = FastAPI(
        title="scanflow-server",
        description=(
            "Comic Page image-to-image translation service. Submit a Page "
            "image and receive the translated Page as a PNG."
        ),
        version="0.1.0",
        lifespan=_lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_allow_origins),
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    runtime = Runtime(
        settings=settings,
        storage=storage,
        pipeline=active_pipeline,
        jobs=active_jobs,
        batches=active_batches,
        workflows=active_workflows,
        pipeline_lock=pipeline_lock,
    )
    app.state.runtime = runtime
    # Back-compat for tests/introspection.
    app.state.config = settings
    app.state.storage = storage
    app.state.job_manager = active_jobs
    app.state.batch_manager = active_batches
    app.state.workflow_manager = active_workflows

    app.include_router(admin.router)
    app.include_router(health.router)
    app.include_router(translate.router)
    app.include_router(jobs.router)
    app.include_router(batches.router)
    app.include_router(fonts.router)
    app.include_router(workflows.router)

    public_dir = _resolve_public_dir()
    if public_dir is not None:
        app.mount("/static", StaticFiles(directory=str(public_dir)), name="static")

        @app.get("/", include_in_schema=False)
        @app.get("/admin", include_in_schema=False)
        @app.get("/admin/{section}", include_in_schema=False)
        def admin_ui(section: str | None = None) -> FileResponse:
            # Avoid shadowing admin API routes like /admin/settings, /admin/tokens, /admin/login.
            if section in {"settings", "tokens", "login", "logout", "session", "api-token"}:
                from fastapi import HTTPException
                raise HTTPException(status_code=404, detail="not found")
            return FileResponse(public_dir / "index.html")

    return app


app = create_app()

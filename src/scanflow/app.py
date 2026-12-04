from __future__ import annotations

import hmac
from contextlib import suppress
from io import BytesIO

from fastapi import Depends, FastAPI, File, Form, HTTPException, Security, UploadFile
from fastapi.responses import JSONResponse, Response
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel

from .config import Config
from .detection.page_detection import (
    SUPPORTED_PAGE_FORMATS,
    InvalidPageError,
)
from .jobs import JobManager, JobQueueFullError, JobRecord
from .languages import SUPPORTED_SOURCE_LANGS, SUPPORTED_TARGET_LANGS
from .pipeline.translation_pipeline import (
    TranslationPipeline,
    TranslationPipelineError,
    TranslationRequest,
)
from .translation import load_translator


class HealthResponse(BaseModel):
    """Readiness details returned by ``GET /health``."""

    status: str
    models: str
    provider: str


class JobSubmittedResponse(BaseModel):
    """Accepted response returned by ``POST /v2/jobs``."""

    job_id: str
    status: str
    status_url: str
    result_url: str


class JobStatusResponse(BaseModel):
    """Status snapshot returned by ``GET /v2/jobs/{job_id}``."""

    job_id: str
    status: str
    stage: str
    created_at: str
    updated_at: str
    error: str | None = None
    detected_source_lang: str | None = None
    text_block_count: int | None = None
    result_url: str | None = None


class JobDeleteResponse(BaseModel):
    """Response returned by ``DELETE /v2/jobs/{job_id}``."""

    job_id: str
    status: str


def _provider_is_configured(config: Config) -> bool:
    """Ask the configured provider whether it can translate.

    A health probe must report unconfigured (503), never a 500 stack trace,
    so any provider load, readiness or cleanup failure counts as not ready.
    """
    translator = None
    try:
        translator = load_translator(config)
        return translator.is_configured()
    except Exception:
        return False
    finally:
        if translator is not None:
            with suppress(Exception):
                close = getattr(translator, "close", None)
                if callable(close):
                    close()


def _valid_page_upload(data: bytes, max_upload_bytes: int) -> bool:
    """Check the multipart Page before any stage consumes the upload."""
    if not data or len(data) > max_upload_bytes:
        return False
    try:
        with Image.open(BytesIO(data)) as page:
            if page.format not in SUPPORTED_PAGE_FORMATS:
                return False
            page.verify()
    except (UnidentifiedImageError, OSError, ValueError):
        return False
    return True


async def _parse_translation_request(
    *,
    file: UploadFile | None,
    target_lang: str | None,
    source_lang: str | None,
    extra_context: str | None,
    max_upload_bytes: int,
) -> TranslationRequest:
    """Validate multipart fields and Page upload before running or queueing."""
    if (
        file is None
        or target_lang not in SUPPORTED_TARGET_LANGS
        or (source_lang is not None and source_lang not in SUPPORTED_SOURCE_LANGS)
    ):
        raise HTTPException(status_code=400, detail="invalid Page translation request")

    page_bytes = await file.read(max_upload_bytes + 1)
    if not _valid_page_upload(page_bytes, max_upload_bytes):
        raise HTTPException(status_code=400, detail="invalid Page upload")

    return TranslationRequest(
        page_bytes=page_bytes,
        target_lang=target_lang,
        source_lang=source_lang,
        extra_context=extra_context or None,
    )


def _job_status_response(job: JobRecord) -> JobStatusResponse:
    return JobStatusResponse(
        job_id=job.job_id,
        status=job.status,
        stage=job.stage,
        created_at=job.created_at,
        updated_at=job.updated_at,
        error=job.error,
        detected_source_lang=job.detected_source_lang,
        text_block_count=job.text_block_count,
        result_url=f"/v2/jobs/{job.job_id}/result" if job.status == "completed" else None,
    )


def create_app(
    config: Config | None = None,
    *,
    pipeline: TranslationPipeline | None = None,
    job_manager: JobManager | None = None,
) -> FastAPI:
    """Build the FastAPI application and its Page translation endpoints."""
    settings = config or Config.from_env()
    active_pipeline = pipeline or TranslationPipeline(settings)
    active_jobs = job_manager or JobManager(
        active_pipeline,
        max_queued_jobs=settings.max_queued_jobs,
        job_ttl_seconds=settings.job_ttl_seconds,
    )
    bearer_scheme = HTTPBearer(auto_error=False)
    api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)

    def _require_api_token(
        credentials: HTTPAuthorizationCredentials | None = Security(bearer_scheme),
        api_key: str | None = Security(api_key_header),
    ) -> None:
        if settings.api_token is None:
            return
        provided = None
        if credentials is not None and credentials.scheme.lower() == "bearer":
            provided = credentials.credentials
        if provided is None and api_key is not None:
            provided = api_key
        if provided is None or not hmac.compare_digest(provided, settings.api_token):
            raise HTTPException(
                status_code=401,
                detail="invalid or missing API token",
                headers={"WWW-Authenticate": "Bearer"},
            )

    app = FastAPI(
        title="scanflow-server",
        version="0.1.0",
        description=(
            "Translate the Text blocks on a comic Page and render the result as "
            "a PNG. The API is synchronous: upload one Page, receive the "
            "translated Page, and read the detected Source language and Text "
            "block count from the response headers."
        ),
    )
    app.state.config = settings
    app.state.pipeline = active_pipeline
    app.state.job_manager = active_jobs

    @app.get(
        "/health",
        response_model=HealthResponse,
        summary="Report service readiness",
        responses={
            503: {
                "model": HealthResponse,
                "description": "The configured translator provider is not ready.",
            }
        },
    )
    def health() -> JSONResponse:
        configured = _provider_is_configured(settings)
        body = {
            "status": "ok" if configured else "unavailable",
            "models": "not_loaded",
            "provider": "configured" if configured else "unconfigured",
        }
        return JSONResponse(body, status_code=200 if configured else 503)

    @app.post(
        "/translate-image",
        response_class=Response,
        summary="Translate a Page image",
        responses={
            200: {
                "description": "The translated Page rendered as a PNG.",
                "content": {"image/png": {"schema": {"type": "string", "format": "binary"}}},
                "headers": {
                    "X-Detected-Source-Lang": {
                        "description": "Source language detected for the Page.",
                        "schema": {"type": "string"},
                    },
                    "X-Text-Block-Count": {
                        "description": "Number of Text blocks translated on the Page.",
                        "schema": {"type": "integer"},
                    },
                },
            },
            400: {"description": "The Page translation request or upload is invalid."},
            401: {
                "description": "Missing or invalid API token when API_TOKEN is configured.",
            },
            422: {
                "description": (
                    "No Text blocks or source text were detected on the Page, "
                    "or the multipart request failed validation."
                )
            },
            504: {"description": "The request timed out or the translation provider failed."},
        },
    )
    async def translate_image(
        _: None = Depends(_require_api_token),
        file: UploadFile | None = File(default=None, description="The Page image to translate."),
        target_lang: str | None = Form(
            default=None, description="Target language code for the translation."
        ),
        source_lang: str | None = Form(
            default=None,
            description=("Optional Source language code; detected automatically when omitted."),
        ),
        extra_context: str | None = Form(
            default=None,
            description="Optional Script or context hint for the translator.",
        ),
    ) -> Response:
        request = await _parse_translation_request(
            file=file,
            target_lang=target_lang,
            source_lang=source_lang,
            extra_context=extra_context,
            max_upload_bytes=settings.max_upload_bytes,
        )
        try:
            result = active_pipeline.translate(request)
        except InvalidPageError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except TranslationPipelineError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

        return Response(
            content=result.png_bytes,
            media_type="image/png",
            headers={
                "X-Detected-Source-Lang": result.detected_source_lang,
                "X-Text-Block-Count": str(result.text_block_count),
            },
        )

    @app.post(
        "/v2/jobs",
        status_code=202,
        response_model=JobSubmittedResponse,
        summary="Enqueue an async Page translation job",
        responses={
            400: {"description": "The Page translation request or upload is invalid."},
            401: {"description": "Missing or invalid API token when API_TOKEN is configured."},
            503: {"description": "The async job queue is currently full."},
        },
    )
    async def submit_job(
        _: None = Depends(_require_api_token),
        file: UploadFile | None = File(default=None, description="The Page image to translate."),
        target_lang: str | None = Form(
            default=None, description="Target language code for the translation."
        ),
        source_lang: str | None = Form(
            default=None,
            description=("Optional Source language code; detected automatically when omitted."),
        ),
        extra_context: str | None = Form(
            default=None,
            description="Optional Script or context hint for the translator.",
        ),
    ) -> JobSubmittedResponse:
        request = await _parse_translation_request(
            file=file,
            target_lang=target_lang,
            source_lang=source_lang,
            extra_context=extra_context,
            max_upload_bytes=settings.max_upload_bytes,
        )
        try:
            job = active_jobs.submit(request)
        except JobQueueFullError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return JobSubmittedResponse(
            job_id=job.job_id,
            status=job.status,
            status_url=f"/v2/jobs/{job.job_id}",
            result_url=f"/v2/jobs/{job.job_id}/result",
        )

    @app.get(
        "/v2/jobs/{job_id}",
        response_model=JobStatusResponse,
        summary="Get async Page translation job status",
        responses={
            401: {"description": "Missing or invalid API token when API_TOKEN is configured."},
            404: {"description": "The job ID was not found or has expired."},
        },
    )
    def get_job_status(job_id: str, _: None = Depends(_require_api_token)) -> JobStatusResponse:
        job = active_jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        return _job_status_response(job)

    @app.get(
        "/v2/jobs/{job_id}/result",
        response_class=Response,
        summary="Fetch completed async Page translation PNG",
        responses={
            200: {
                "description": "The translated Page rendered as a PNG.",
                "content": {"image/png": {"schema": {"type": "string", "format": "binary"}}},
                "headers": {
                    "X-Detected-Source-Lang": {
                        "description": "Source language detected for the Page.",
                        "schema": {"type": "string"},
                    },
                    "X-Text-Block-Count": {
                        "description": "Number of Text blocks translated on the Page.",
                        "schema": {"type": "integer"},
                    },
                },
            },
            401: {"description": "Missing or invalid API token when API_TOKEN is configured."},
            404: {"description": "The job ID was not found or has expired."},
            409: {"description": "The job is not completed yet or was cancelled."},
            422: {"description": "No Text blocks or source text were detected on the Page."},
            504: {"description": "The request timed out or the translation provider failed."},
        },
    )
    def get_job_result(job_id: str, _: None = Depends(_require_api_token)) -> Response:
        job = active_jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        if job.status in {"queued", "running", "cancelled"}:
            raise HTTPException(status_code=409, detail=f"job is {job.status}")
        if job.status == "failed":
            raise HTTPException(
                status_code=job.error_status_code or 500,
                detail=job.error or "Page translation failed",
            )
        if job.png_bytes is None:
            raise HTTPException(status_code=500, detail="completed job result is unavailable")
        return Response(
            content=job.png_bytes,
            media_type="image/png",
            headers={
                "X-Detected-Source-Lang": job.detected_source_lang or "",
                "X-Text-Block-Count": str(job.text_block_count or 0),
            },
        )

    @app.delete(
        "/v2/jobs/{job_id}",
        response_model=JobDeleteResponse,
        summary="Cancel a queued job or delete a finished job",
        responses={
            401: {"description": "Missing or invalid API token when API_TOKEN is configured."},
            404: {"description": "The job ID was not found or has expired."},
        },
    )
    def delete_job(job_id: str, _: None = Depends(_require_api_token)) -> JobDeleteResponse:
        job = active_jobs.cancel_or_delete(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        return JobDeleteResponse(job_id=job.job_id, status=job.status)

    return app


app = create_app()

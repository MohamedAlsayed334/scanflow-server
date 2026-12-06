from __future__ import annotations

import base64
import hashlib
import hmac
from contextlib import asynccontextmanager, suppress
from dataclasses import replace
from io import BytesIO
import json
from pathlib import Path
import secrets
import threading
import time

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Security, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel

from .batches import (
    BatchManager,
    BatchPageInput,
    BatchRecord,
    extract_pages_from_archive,
)
from .config import Config
from .detection.page_detection import (
    SUPPORTED_PAGE_FORMATS,
    InvalidPageError,
)
from .inpainting import SUPPORTED_INPAINT_MODELS
from .jobs import JobManager, JobQueueFullError, JobRecord
from .languages import (
    SUPPORTED_SOURCE_LANGS,
    SUPPORTED_TARGET_LANGS,
    V2_SUPPORTED_SOURCE_LANGS,
    V2_SUPPORTED_TARGET_LANGS,
)
from .pipeline.translation_pipeline import (
    TranslationPipeline,
    TranslationPipelineError,
    TranslationRequest,
)
from .rendering.fonts import (
    delete_custom_font_file,
    install_custom_font_bytes,
    list_font_presets,
    render_font_preview_png,
)
from .storage import Storage
from .translation import load_translator
from .workflows import WorkflowDefinition, WorkflowManager, WorkflowRunRecord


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


class BatchSubmittedResponse(BaseModel):
    """Accepted response returned by ``POST /v2/batches``."""

    batch_id: str
    status: str
    total_pages: int
    status_url: str
    result_url: str


class BatchPageStatusResponse(BaseModel):
    """Per-Page status inside ``GET /v2/batches/{batch_id}``."""

    filename: str
    status: str
    detected_source_lang: str | None = None
    text_block_count: int | None = None
    error: str | None = None


class BatchStatusResponse(BaseModel):
    """Status snapshot returned by ``GET /v2/batches/{batch_id}``."""

    batch_id: str
    status: str
    total_pages: int
    completed_pages: int
    failed_pages: int
    fail_fast: bool
    output_format: str
    created_at: str
    updated_at: str
    error: str | None = None
    pages: list[BatchPageStatusResponse]
    result_url: str | None = None


class BatchDeleteResponse(BaseModel):
    """Response returned by ``DELETE /v2/batches/{batch_id}``."""

    batch_id: str
    status: str


class AdminLoginRequest(BaseModel):
    """Password submitted to the internal Admin Studio login form."""

    password: str = ""


class AdminTokenVerifyRequest(BaseModel):
    """Candidate API token submitted from the Admin Studio Settings panel."""

    token: str = ""


class WorkflowUpsertRequest(BaseModel):
    """Saved automated translation workflow definition."""

    workflow_id: str | None = None
    name: str
    description: str = ""
    source_type: str = "local_dir"
    source_config: dict[str, object] = {}
    destination_type: str = "archive"
    destination_config: dict[str, object] = {}
    pipeline_config: dict[str, object] = {}
    trigger_type: str = "manual"
    trigger_config: dict[str, object] = {}
    enabled: bool = True


class TokenCreateRequest(BaseModel):
    """Create a named API token persisted in SQLite."""

    name: str = "API Token"


class RuntimeSettingsUpdateRequest(BaseModel):
    """Live pipeline defaults persisted in SQLite."""

    default_inpaint_model: str | None = None
    auto_text_color: bool | None = None
    ocr_retry_enabled: bool | None = None
    default_fonts_by_lang: dict[str, str] | None = None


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


def _parse_glossary_json(raw: str | None) -> dict[str, str] | None:
    """Parse an optional JSON object mapping source terms to translations."""
    if raw is None or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="glossary must be valid JSON") from exc
    if not isinstance(parsed, dict) or not all(
        isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip()
        for k, v in parsed.items()
    ):
        raise HTTPException(
            status_code=400,
            detail="glossary must be a JSON object mapping strings to strings",
        )
    return parsed


async def _parse_translation_request(
    *,
    file: UploadFile | None,
    target_lang: str | None,
    source_lang: str | None,
    extra_context: str | None,
    max_upload_bytes: int,
    allow_v2_languages: bool = False,
    ocr_retry: bool | None = None,
    glossary_raw: str | None = None,
    inpaint_model: str | None = None,
    font_family: str | None = None,
) -> TranslationRequest:
    """Validate multipart fields and Page upload before running or queueing."""
    allowed_targets = V2_SUPPORTED_TARGET_LANGS if allow_v2_languages else SUPPORTED_TARGET_LANGS
    allowed_sources = V2_SUPPORTED_SOURCE_LANGS if allow_v2_languages else SUPPORTED_SOURCE_LANGS
    clean_inpaint = inpaint_model.strip().lower() if inpaint_model else None
    if (
        file is None
        or target_lang not in allowed_targets
        or (source_lang is not None and source_lang not in allowed_sources)
        or (clean_inpaint is not None and clean_inpaint not in SUPPORTED_INPAINT_MODELS)
    ):
        raise HTTPException(status_code=400, detail="invalid Page translation request")

    glossary = _parse_glossary_json(glossary_raw) if allow_v2_languages else None
    page_bytes = await file.read(max_upload_bytes + 1)
    if not _valid_page_upload(page_bytes, max_upload_bytes):
        raise HTTPException(status_code=400, detail="invalid Page upload")

    return TranslationRequest(
        page_bytes=page_bytes,
        target_lang=target_lang,
        source_lang=source_lang,
        extra_context=extra_context or None,
        ocr_retry=ocr_retry,
        allow_v2_languages=allow_v2_languages,
        glossary=glossary,
        inpaint_model=clean_inpaint,
        font_family=(font_family or "").strip() or None,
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


def _batch_status_response(batch: BatchRecord) -> BatchStatusResponse:
    has_archive = batch.status in {"completed", "partial_failure"}
    return BatchStatusResponse(
        batch_id=batch.batch_id,
        status=batch.status,
        total_pages=batch.total_pages,
        completed_pages=batch.completed_pages,
        failed_pages=batch.failed_pages,
        fail_fast=batch.fail_fast,
        output_format=batch.output_format,
        created_at=batch.created_at,
        updated_at=batch.updated_at,
        error=batch.error,
        pages=[
            BatchPageStatusResponse(
                filename=page.filename,
                status=page.status,
                detected_source_lang=page.detected_source_lang,
                text_block_count=page.text_block_count,
                error=page.error,
            )
            for page in batch.pages
        ],
        result_url=f"/v2/batches/{batch.batch_id}/result" if has_archive else None,
    )


_PUBLIC_DIR_CANDIDATES = (
    Path(__file__).resolve().parents[2] / "public",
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
    storage: Storage | None = None,
) -> FastAPI:
    """Build the FastAPI application and its Page translation endpoints."""
    settings = config or Config.from_env()
    active_storage = storage or Storage(settings.db_path)
    saved_runtime = active_storage.get_settings()
    effective_inpaint = saved_runtime.get("default_inpaint_model") or settings.inpaint_model
    if effective_inpaint in SUPPORTED_INPAINT_MODELS:
        settings = replace(settings, inpaint_model=effective_inpaint)
    if "auto_text_color" in saved_runtime:
        settings = replace(settings, auto_text_color=bool(saved_runtime["auto_text_color"]))
    if "ocr_retry_enabled" in saved_runtime:
        settings = replace(settings, ocr_retry_enabled=bool(saved_runtime["ocr_retry_enabled"]))

    active_pipeline = pipeline or TranslationPipeline(settings)
    pipeline_lock = threading.Lock()
    active_jobs = job_manager or JobManager(
        active_pipeline,
        max_queued_jobs=settings.max_queued_jobs,
        job_ttl_seconds=settings.job_ttl_seconds,
        pipeline_lock=pipeline_lock,
        storage=active_storage,
    )
    active_batches = batch_manager or BatchManager(
        active_pipeline,
        max_queued_batches=settings.max_queued_jobs,
        batch_ttl_seconds=settings.job_ttl_seconds,
        pipeline_lock=pipeline_lock,
        storage=active_storage,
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
        validate_page_fn=_valid_page_upload,
        storage=active_storage,
    )
    bearer_scheme = HTTPBearer(auto_error=False)
    api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)

    # The Admin Studio has its own login password (ADMIN_PASSWORD) and a signed,
    # HttpOnly session cookie. The public translation API keeps using API_TOKEN;
    # a valid admin session is also accepted on API routes so the Studio works
    # without pasting the API token into the browser.
    admin_cookie_name = "scanflow_admin_session"
    admin_login_expected = settings.admin_password or settings.api_token
    admin_signing_key = hashlib.sha256(
        (
            "scanflow-admin-session|"
            + (settings.admin_password or settings.api_token or secrets.token_hex(32))
        ).encode("utf-8")
    ).digest()

    def _secrets_match(provided: str, expected: str) -> bool:
        return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))

    def _issue_admin_session() -> str:
        expires_at = int(time.time() + settings.admin_session_ttl_seconds)
        payload = (
            base64.urlsafe_b64encode(
                json.dumps({"sub": "admin", "exp": expires_at}).encode("utf-8")
            )
            .rstrip(b"=")
            .decode("ascii")
        )
        signature = hmac.new(
            admin_signing_key, payload.encode("ascii"), hashlib.sha256
        ).hexdigest()
        return f"{payload}.{signature}"

    def _admin_session_is_valid(request: Request) -> bool:
        raw = request.cookies.get(admin_cookie_name)
        if not raw:
            return False
        try:
            payload, signature = raw.split(".", 1)
        except ValueError:
            return False
        expected = hmac.new(
            admin_signing_key, payload.encode("ascii"), hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(signature, expected):
            return False
        try:
            padded = payload + "=" * (-len(payload) % 4)
            data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
            expires_at = int(data.get("exp") or 0)
        except (ValueError, TypeError):
            return False
        return data.get("sub") == "admin" and expires_at > time.time()

    def _require_admin_session(request: Request) -> None:
        if not _admin_session_is_valid(request):
            raise HTTPException(
                status_code=401,
                detail="admin session required",
                headers={"WWW-Authenticate": "AdminSession"},
            )

    def _admin_login_mode() -> str:
        if settings.admin_password is not None:
            return "admin_password"
        if settings.api_token is not None:
            return "api_token"
        return "open"

    def _cookie_is_secure(request: Request) -> bool:
        forwarded = request.headers.get("x-forwarded-proto", "")
        scheme = forwarded.split(",")[0].strip().lower() or request.url.scheme
        return scheme == "https"

    def _api_token_required() -> bool:
        return settings.api_token is not None or active_storage.has_api_tokens()

    def _is_valid_api_token(candidate: str) -> bool:
        if settings.api_token is not None and _secrets_match(candidate, settings.api_token):
            return True
        return active_storage.verify_api_token(candidate)

    def _apply_runtime_defaults(req: TranslationRequest) -> TranslationRequest:
        saved = active_storage.get_settings()
        default_fonts = saved.get("default_fonts_by_lang") or {}
        inpaint = req.inpaint_model or saved.get("default_inpaint_model") or settings.inpaint_model
        ocr_retry = (
            req.ocr_retry
            if req.ocr_retry is not None
            else saved.get("ocr_retry_enabled", settings.ocr_retry_enabled)
        )
        font_family = req.font_family
        if (not font_family or font_family.lower() == "auto") and isinstance(default_fonts, dict):
            lang_default = str(default_fonts.get(req.target_lang) or "").strip()
            if lang_default:
                font_family = lang_default
        return replace(
            req,
            inpaint_model=inpaint,
            ocr_retry=ocr_retry,
            font_family=font_family,
        )

    def _admin_login_response(request: Request) -> JSONResponse:
        response = JSONResponse(
            {
                "authenticated": True,
                "login_mode": _admin_login_mode(),
                "api_token_required": _api_token_required(),
            }
        )
        response.set_cookie(
            admin_cookie_name,
            _issue_admin_session(),
            max_age=max(1, int(settings.admin_session_ttl_seconds)),
            httponly=True,
            samesite="lax",
            secure=_cookie_is_secure(request),
            path="/",
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    def _require_api_token(
        request: Request,
        credentials: HTTPAuthorizationCredentials | None = Security(bearer_scheme),
        api_key: str | None = Security(api_key_header),
    ) -> None:
        if _admin_session_is_valid(request):
            return
        if not _api_token_required():
            return
        provided = None
        if credentials is not None and credentials.scheme.lower() == "bearer":
            provided = credentials.credentials
        if provided is None and api_key is not None:
            provided = api_key
        if provided is None or not _is_valid_api_token(provided):
            raise HTTPException(
                status_code=401,
                detail="invalid or missing API token",
                headers={"WWW-Authenticate": "Bearer"},
            )

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        active_workflows.start_scheduler()
        try:
            yield
        finally:
            active_workflows.shutdown()
            active_jobs.shutdown()
            active_batches.shutdown()
            if storage is None:
                active_storage.close()

    app = FastAPI(
        title="scanflow-server",
        version="0.1.0",
        lifespan=_lifespan,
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
    app.state.batch_manager = active_batches
    app.state.workflow_manager = active_workflows
    app.state.storage = active_storage

    @app.post("/admin/login", include_in_schema=False)
    def admin_login(payload: AdminLoginRequest, request: Request) -> JSONResponse:
        if admin_login_expected is not None and not _secrets_match(
            payload.password, admin_login_expected
        ):
            raise HTTPException(status_code=401, detail="invalid admin password")
        return _admin_login_response(request)

    @app.post("/admin/logout", include_in_schema=False)
    def admin_logout() -> JSONResponse:
        response = JSONResponse({"authenticated": False})
        response.delete_cookie(admin_cookie_name, path="/")
        return response

    @app.get("/admin/session", include_in_schema=False)
    def admin_session(request: Request) -> dict[str, object]:
        return {
            "authenticated": _admin_session_is_valid(request),
            "login_mode": _admin_login_mode(),
            "admin_auth_required": admin_login_expected is not None,
            "api_token_required": _api_token_required(),
            "session_ttl_seconds": settings.admin_session_ttl_seconds,
        }

    @app.get("/admin/api-token", include_in_schema=False)
    def admin_api_token(_: None = Depends(_require_admin_session)) -> JSONResponse:
        return JSONResponse(
            {
                "configured": settings.api_token is not None,
                "api_token": settings.api_token,
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/admin/api-token/verify", include_in_schema=False)
    def admin_verify_api_token(
        payload: AdminTokenVerifyRequest,
        _: None = Depends(_require_admin_session),
    ) -> JSONResponse:
        valid = not _api_token_required() or _is_valid_api_token(payload.token)
        return JSONResponse({"valid": valid}, headers={"Cache-Control": "no-store"})

    @app.get("/admin/tokens", include_in_schema=False)
    def admin_list_tokens(_: None = Depends(_require_admin_session)) -> JSONResponse:
        return JSONResponse(
            {
                "env_token_configured": settings.api_token is not None,
                "tokens": active_storage.list_api_tokens(),
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/admin/tokens", status_code=201, include_in_schema=False)
    def admin_create_token(
        payload: TokenCreateRequest,
        _: None = Depends(_require_admin_session),
    ) -> JSONResponse:
        created = active_storage.create_api_token(payload.name)
        return JSONResponse(created, status_code=201, headers={"Cache-Control": "no-store"})

    @app.delete("/admin/tokens/{token_id}", include_in_schema=False)
    def admin_delete_token(
        token_id: str,
        _: None = Depends(_require_admin_session),
    ) -> dict[str, object]:
        if not active_storage.delete_api_token(token_id):
            raise HTTPException(status_code=404, detail="token not found")
        return {"id": token_id, "deleted": True}

    @app.get("/admin/settings", include_in_schema=False)
    def admin_get_settings(_: None = Depends(_require_admin_session)) -> dict[str, object]:
        saved = active_storage.get_settings()
        return {
            "default_inpaint_model": saved.get("default_inpaint_model", settings.inpaint_model),
            "auto_text_color": saved.get("auto_text_color", settings.auto_text_color),
            "ocr_retry_enabled": saved.get("ocr_retry_enabled", settings.ocr_retry_enabled),
            "default_fonts_by_lang": saved.get("default_fonts_by_lang", {}),
        }

    @app.put("/admin/settings", include_in_schema=False)
    def admin_update_settings(
        payload: RuntimeSettingsUpdateRequest,
        _: None = Depends(_require_admin_session),
    ) -> dict[str, object]:
        patch: dict[str, object] = {}
        if payload.default_inpaint_model is not None:
            model = payload.default_inpaint_model.strip().lower()
            if model not in SUPPORTED_INPAINT_MODELS:
                raise HTTPException(status_code=400, detail="invalid default_inpaint_model")
            patch["default_inpaint_model"] = model
        if payload.auto_text_color is not None:
            patch["auto_text_color"] = bool(payload.auto_text_color)
        if payload.ocr_retry_enabled is not None:
            patch["ocr_retry_enabled"] = bool(payload.ocr_retry_enabled)
        if payload.default_fonts_by_lang is not None:
            cleaned_fonts = {
                str(k).strip(): str(v).strip()
                for k, v in payload.default_fonts_by_lang.items()
                if str(k).strip() and str(v).strip()
            }
            patch["default_fonts_by_lang"] = cleaned_fonts

        saved = active_storage.update_settings(patch)
        active_pipeline.config = replace(
            active_pipeline.config,
            inpaint_model=saved.get("default_inpaint_model", settings.inpaint_model),
            auto_text_color=saved.get("auto_text_color", settings.auto_text_color),
            ocr_retry_enabled=saved.get("ocr_retry_enabled", settings.ocr_retry_enabled),
        )
        return admin_get_settings(None)

    if settings.cors_allow_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(settings.cors_allow_origins),
            allow_credentials=False,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=[
                "X-Detected-Source-Lang",
                "X-Text-Block-Count",
                "X-Inpaint-Model",
                "X-Font-Family",
                "X-Completed-Pages",
                "X-Failed-Pages",
                "Content-Disposition",
            ],
        )

    public_dir = _resolve_public_dir()
    if public_dir is not None:
        app.mount("/static", StaticFiles(directory=str(public_dir)), name="static")

        @app.get("/", include_in_schema=False)
        @app.get("/admin", include_in_schema=False)
        @app.get("/admin/{section}", include_in_schema=False)
        def admin_ui(section: str | None = None) -> FileResponse:
            _ = section
            return FileResponse(public_dir / "index.html")

    @app.get(
        "/v2/info",
        summary="Report server capabilities, models, languages, and font presets",
    )
    def server_info() -> dict[str, object]:
        saved = active_storage.get_settings()
        return {
            "version": "0.1.0",
            "auth_required": _api_token_required(),
            "api_token_required": _api_token_required(),
            "admin_auth_required": admin_login_expected is not None,
            "admin_login_mode": _admin_login_mode(),
            "admin_session_ttl_seconds": settings.admin_session_ttl_seconds,
            "provider": settings.translator_provider,
            "default_inpaint_model": saved.get("default_inpaint_model", settings.inpaint_model),
            "inpaint_models": sorted(SUPPORTED_INPAINT_MODELS),
            "v1_source_languages": sorted(SUPPORTED_SOURCE_LANGS),
            "v1_target_languages": sorted(SUPPORTED_TARGET_LANGS),
            "v2_source_languages": sorted(V2_SUPPORTED_SOURCE_LANGS),
            "v2_target_languages": sorted(V2_SUPPORTED_TARGET_LANGS),
            "auto_install_fonts": settings.auto_install_fonts,
            "auto_text_color": saved.get("auto_text_color", settings.auto_text_color),
            "ocr_retry_enabled": saved.get("ocr_retry_enabled", settings.ocr_retry_enabled),
            "default_fonts_by_lang": saved.get("default_fonts_by_lang", {}),
            "keep_models_loaded": settings.keep_models_loaded,
            "ort_intra_op_threads": settings.ort_intra_op_threads,
            "workflow_data_dir": str(settings.workflow_data_dir),
            "workflow_allow_commands": settings.workflow_allow_commands,
            "font_presets": list_font_presets(),
            "custom_fonts": active_storage.list_custom_fonts(),
            "cors_allow_origins": list(settings.cors_allow_origins),
            "max_upload_bytes": settings.max_upload_bytes,
            "max_batch_pages": settings.max_batch_pages,
            "max_batch_bytes": settings.max_batch_bytes,
            "request_timeout_seconds": settings.request_timeout_seconds,
        }

    @app.get(
        "/v2/auth/verify",
        summary="Verify API token for the Admin UI",
        responses={401: {"description": "Missing or invalid API token."}},
    )
    def verify_auth(_: None = Depends(_require_api_token)) -> dict[str, bool]:
        return {"authenticated": True, "auth_required": _api_token_required()}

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
        inpaint_model: str | None = Form(
            default=None,
            description="Inpainting model ('aot' for low RAM or 'lama'). Defaults to INPAINT_MODEL.",
        ),
        font_family: str | None = Form(
            default=None,
            description="Optional Qt font family (or 'auto') used when rendering translated text.",
        ),
    ) -> Response:
        request = _apply_runtime_defaults(
            await _parse_translation_request(
                file=file,
                target_lang=target_lang,
                source_lang=source_lang,
                extra_context=extra_context,
                max_upload_bytes=settings.max_upload_bytes,
                inpaint_model=inpaint_model,
                font_family=font_family,
            )
        )
        try:
            result = active_pipeline.translate(request)
        except InvalidPageError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except TranslationPipelineError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

        headers = {
            "X-Detected-Source-Lang": result.detected_source_lang,
            "X-Text-Block-Count": str(result.text_block_count),
        }
        if result.inpaint_model:
            headers["X-Inpaint-Model"] = result.inpaint_model
        if result.font_family:
            headers["X-Font-Family"] = result.font_family
        return Response(
            content=result.png_bytes,
            media_type="image/png",
            headers=headers,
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
        ocr_retry: bool | None = Form(
            default=None,
            description="Optional cross-engine OCR retry override for low-confidence/empty blocks.",
        ),
        glossary: str | None = Form(
            default=None,
            description="Optional JSON object mapping source terms to preferred translations.",
        ),
        inpaint_model: str | None = Form(
            default=None,
            description="Inpainting model ('aot' for low RAM or 'lama'). Defaults to INPAINT_MODEL.",
        ),
        font_family: str | None = Form(
            default=None,
            description="Optional Qt font family (or 'auto') used when rendering translated text.",
        ),
    ) -> JobSubmittedResponse:
        request = _apply_runtime_defaults(
            await _parse_translation_request(
                file=file,
                target_lang=target_lang,
                source_lang=source_lang,
                extra_context=extra_context,
                max_upload_bytes=settings.max_upload_bytes,
                allow_v2_languages=True,
                ocr_retry=ocr_retry,
                glossary_raw=glossary,
                inpaint_model=inpaint_model,
                font_family=font_family,
            )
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
        result_headers = {
            "X-Detected-Source-Lang": job.detected_source_lang or "",
            "X-Text-Block-Count": str(job.text_block_count or 0),
        }
        if job.inpaint_model:
            result_headers["X-Inpaint-Model"] = job.inpaint_model
        if job.font_family:
            result_headers["X-Font-Family"] = job.font_family
        return Response(
            content=job.png_bytes,
            media_type="image/png",
            headers=result_headers,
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

    @app.post(
        "/v2/batches",
        status_code=202,
        response_model=BatchSubmittedResponse,
        summary="Enqueue a multi-Page or .zip/.cbz batch translation job",
        responses={
            400: {"description": "The batch request, archive, or Page upload is invalid."},
            401: {"description": "Missing or invalid API token when API_TOKEN is configured."},
            503: {"description": "The async batch queue is currently full."},
        },
    )
    async def submit_batch(
        _: None = Depends(_require_api_token),
        files: list[UploadFile] | None = File(
            default=None, description="Multiple Page images to translate in order."
        ),
        archive: UploadFile | None = File(
            default=None, description="A .zip or .cbz archive containing Page images."
        ),
        target_lang: str | None = Form(
            default=None, description="Target language code for all Pages in the batch."
        ),
        source_lang: str | None = Form(
            default=None,
            description="Optional Source language code; auto-detected per Page when omitted.",
        ),
        extra_context: str | None = Form(
            default=None,
            description="Optional shared chapter/context hint passed to the translator.",
        ),
        fail_fast: bool = Form(
            default=False,
            description="Stop the batch on the first Page error instead of isolating failures.",
        ),
        output_format: str = Form(
            default="zip",
            description="Output archive extension: 'zip' or 'cbz'.",
        ),
        ocr_retry: bool | None = Form(
            default=None,
            description="Optional cross-engine OCR retry override for low-confidence/empty blocks.",
        ),
        glossary: str | None = Form(
            default=None,
            description="Optional JSON object mapping source terms to preferred translations.",
        ),
        inpaint_model: str | None = Form(
            default=None,
            description="Inpainting model ('aot' for low RAM or 'lama'). Defaults to INPAINT_MODEL.",
        ),
        font_family: str | None = Form(
            default=None,
            description="Optional Qt font family (or 'auto') used when rendering translated text.",
        ),
    ) -> BatchSubmittedResponse:
        clean_inpaint = inpaint_model.strip().lower() if inpaint_model else None
        if (
            target_lang not in V2_SUPPORTED_TARGET_LANGS
            or (source_lang is not None and source_lang not in V2_SUPPORTED_SOURCE_LANGS)
            or output_format not in {"zip", "cbz"}
            or (clean_inpaint is not None and clean_inpaint not in SUPPORTED_INPAINT_MODELS)
        ):
            raise HTTPException(status_code=400, detail="invalid batch translation request")
        parsed_glossary = _parse_glossary_json(glossary)
        clean_font = (font_family or "").strip() or None

        upload_files = [f for f in (files or []) if f is not None]
        if (bool(upload_files) and archive is not None) or (not upload_files and archive is None):
            raise HTTPException(
                status_code=400,
                detail="supply either 'files' or a single '.zip'/'.cbz' 'archive'",
            )

        pages: list[BatchPageInput] = []
        if archive is not None:
            archive_bytes = await archive.read(settings.max_batch_bytes + 1)
            if len(archive_bytes) > settings.max_batch_bytes:
                raise HTTPException(status_code=400, detail="batch archive exceeds upload limit")
            try:
                pages = extract_pages_from_archive(
                    archive_bytes,
                    max_pages=settings.max_batch_pages,
                    max_page_bytes=settings.max_upload_bytes,
                    validate_page_fn=_valid_page_upload,
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        else:
            if len(upload_files) > settings.max_batch_pages:
                raise HTTPException(
                    status_code=400,
                    detail=f"batch exceeds maximum of {settings.max_batch_pages} Pages",
                )
            total_bytes = 0
            for idx, item in enumerate(upload_files):
                data = await item.read(settings.max_upload_bytes + 1)
                total_bytes += len(data)
                if total_bytes > settings.max_batch_bytes or not _valid_page_upload(
                    data, settings.max_upload_bytes
                ):
                    raise HTTPException(status_code=400, detail="invalid Page upload in batch")
                filename = item.filename or f"page_{idx + 1:03d}.png"
                pages.append(BatchPageInput(filename=filename, page_bytes=data))

        resolved_defaults = _apply_runtime_defaults(
            TranslationRequest(
                page_bytes=b"",
                target_lang=target_lang,
                source_lang=source_lang,
                ocr_retry=ocr_retry,
                inpaint_model=clean_inpaint,
                font_family=clean_font,
            )
        )
        try:
            batch = active_batches.submit(
                pages,
                target_lang=target_lang,
                source_lang=source_lang,
                extra_context=extra_context or None,
                fail_fast=fail_fast,
                output_format=output_format,  # type: ignore[arg-type]
                ocr_retry=resolved_defaults.ocr_retry,
                allow_v2_languages=True,
                glossary=parsed_glossary,
                inpaint_model=resolved_defaults.inpaint_model,
                font_family=resolved_defaults.font_family,
            )
        except JobQueueFullError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        return BatchSubmittedResponse(
            batch_id=batch.batch_id,
            status=batch.status,
            total_pages=batch.total_pages,
            status_url=f"/v2/batches/{batch.batch_id}",
            result_url=f"/v2/batches/{batch.batch_id}/result",
        )

    @app.get(
        "/v2/batches/{batch_id}",
        response_model=BatchStatusResponse,
        summary="Get batch translation progress and per-Page status",
        responses={
            401: {"description": "Missing or invalid API token when API_TOKEN is configured."},
            404: {"description": "The batch ID was not found or has expired."},
        },
    )
    def get_batch_status(
        batch_id: str, _: None = Depends(_require_api_token)
    ) -> BatchStatusResponse:
        batch = active_batches.get(batch_id)
        if batch is None:
            raise HTTPException(status_code=404, detail="batch not found")
        return _batch_status_response(batch)

    @app.get(
        "/v2/batches/{batch_id}/result",
        response_class=Response,
        summary="Download translated batch archive (.zip or .cbz)",
        responses={
            200: {
                "description": "ZIP/CBZ archive of translated Pages and manifest.json.",
                "content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}},
                "headers": {
                    "X-Completed-Pages": {
                        "description": "Number of Pages translated successfully.",
                        "schema": {"type": "integer"},
                    },
                    "X-Failed-Pages": {
                        "description": "Number of Pages that failed translation.",
                        "schema": {"type": "integer"},
                    },
                },
            },
            401: {"description": "Missing or invalid API token when API_TOKEN is configured."},
            404: {"description": "The batch ID was not found or has expired."},
            409: {"description": "The batch is not completed yet or was cancelled."},
            422: {"description": "All Pages in the batch failed or fail_fast aborted the batch."},
            504: {"description": "Batch failed due to timeout or provider error."},
        },
    )
    def get_batch_result(batch_id: str, _: None = Depends(_require_api_token)) -> Response:
        batch = active_batches.get(batch_id)
        if batch is None:
            raise HTTPException(status_code=404, detail="batch not found")
        if batch.status in {"queued", "running", "cancelled"}:
            raise HTTPException(status_code=409, detail=f"batch is {batch.status}")
        if batch.status == "failed" or batch.archive_bytes is None:
            raise HTTPException(
                status_code=batch.error_status_code or 500,
                detail=batch.error or "batch translation failed",
            )
        ext = batch.output_format
        return Response(
            content=batch.archive_bytes,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="translated.{ext}"',
                "X-Completed-Pages": str(batch.completed_pages),
                "X-Failed-Pages": str(batch.failed_pages),
            },
        )

    @app.delete(
        "/v2/batches/{batch_id}",
        response_model=BatchDeleteResponse,
        summary="Cancel a queued/running batch or delete a finished batch",
        responses={
            401: {"description": "Missing or invalid API token when API_TOKEN is configured."},
            404: {"description": "The batch ID was not found or has expired."},
        },
    )
    def delete_batch(batch_id: str, _: None = Depends(_require_api_token)) -> BatchDeleteResponse:
        batch = active_batches.cancel_or_delete(batch_id)
        if batch is None:
            raise HTTPException(status_code=404, detail="batch not found")
        return BatchDeleteResponse(batch_id=batch.batch_id, status=batch.status)

    @app.get(
        "/v2/jobs",
        summary="List recent and active async Page translation jobs",
    )
    def list_jobs(_: None = Depends(_require_api_token)) -> dict[str, object]:
        return {"jobs": [_job_status_response(job).model_dump() for job in active_jobs.list_jobs()]}

    @app.get(
        "/v2/batches",
        summary="List recent and active batch translation jobs",
    )
    def list_batches(_: None = Depends(_require_api_token)) -> dict[str, object]:
        return {
            "batches": [
                _batch_status_response(batch).model_dump()
                for batch in active_batches.list_batches()
            ]
        }

    def _workflow_dict(wf: WorkflowDefinition) -> dict[str, object]:
        return {
            "workflow_id": wf.workflow_id,
            "name": wf.name,
            "description": wf.description,
            "source_type": wf.source_type,
            "source_config": wf.source_config,
            "destination_type": wf.destination_type,
            "destination_config": wf.destination_config,
            "pipeline_config": wf.pipeline_config,
            "trigger_type": wf.trigger_type,
            "trigger_config": wf.trigger_config,
            "enabled": wf.enabled,
            "last_run_at": wf.last_run_at,
            "next_run_at": wf.next_run_at,
            "created_at": wf.created_at,
            "updated_at": wf.updated_at,
        }

    def _workflow_run_dict(run: WorkflowRunRecord) -> dict[str, object]:
        has_archive = (
            run.destination_type == "archive"
            and run.status in {"completed", "partial_failure"}
            and run.completed_pages > 0
        )
        return {
            "run_id": run.run_id,
            "workflow_id": run.workflow_id,
            "workflow_name": run.workflow_name,
            "status": run.status,
            "trigger_reason": run.trigger_reason,
            "total_pages": run.total_pages,
            "completed_pages": run.completed_pages,
            "failed_pages": run.failed_pages,
            "destination_type": run.destination_type,
            "archive_format": run.archive_format,
            "created_at": run.created_at,
            "updated_at": run.updated_at,
            "error": run.error,
            "logs": run.logs,
            "pages": [
                {
                    "filename": page.filename,
                    "source": page.source,
                    "status": page.status,
                    "detected_source_lang": page.detected_source_lang,
                    "text_block_count": page.text_block_count,
                    "destination_ref": page.destination_ref,
                    "error": page.error,
                }
                for page in run.pages
            ],
            "result_url": f"/v2/workflows/runs/{run.run_id}/result" if has_archive else None,
        }

    @app.get("/v2/fonts", summary="List built-in preset fonts and uploaded custom fonts")
    def list_fonts(_: None = Depends(_require_api_token)) -> dict[str, object]:
        saved = active_storage.get_settings()
        return {
            "presets": list_font_presets(),
            "custom": active_storage.list_custom_fonts(),
            "defaults": saved.get("default_fonts_by_lang", {}),
        }

    @app.post("/v2/fonts/upload", status_code=201, summary="Upload a custom .ttf or .otf font")
    async def upload_font(
        _: None = Depends(_require_api_token),
        file: UploadFile | None = File(default=None, description=".ttf or .otf font file"),
        scripts: str = Form(default="ar,en", description="Comma-separated script/language tags"),
    ) -> dict[str, object]:
        if file is None:
            raise HTTPException(status_code=400, detail="font file is required")
        data = await file.read(25 * 1024 * 1024 + 1)
        try:
            family, saved_filename = install_custom_font_bytes(
                file.filename or "font.ttf",
                data,
                model_dir=settings.model_dir,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        parsed_scripts = [s.strip().lower() for s in scripts.split(",") if s.strip()] or ["ar", "en"]
        return active_storage.add_custom_font(
            family=family,
            filename=saved_filename,
            scripts=parsed_scripts,
        )

    @app.delete("/v2/fonts/{font_id}", summary="Delete an uploaded custom font")
    def delete_font(font_id: str, _: None = Depends(_require_api_token)) -> dict[str, object]:
        removed = active_storage.delete_custom_font(font_id)
        if removed is None:
            raise HTTPException(status_code=404, detail="font not found")
        delete_custom_font_file(removed["filename"], model_dir=settings.model_dir)
        return {"id": font_id, "deleted": True}

    @app.get("/v2/fonts/preview", response_class=Response, summary="Render a font preview PNG")
    def preview_font(
        family: str = "",
        target_lang: str = "ar",
        text: str = "",
        _: None = Depends(_require_api_token),
    ) -> Response:
        try:
            png = render_font_preview_png(
                family,
                text,
                target_lang=target_lang,
                model_dir=settings.model_dir,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return Response(content=png, media_type="image/png")

    @app.post(
        "/v2/debug/inspect",
        summary="Translate a Page and return intermediate detection, mask, and clean layers",
    )
    async def inspect_translation_layers(
        _: None = Depends(_require_api_token),
        file: UploadFile | None = File(default=None),
        target_lang: str | None = Form(default=None),
        source_lang: str | None = Form(default=None),
        extra_context: str | None = Form(default=None),
        ocr_retry: bool | None = Form(default=None),
        glossary: str | None = Form(default=None),
        inpaint_model: str | None = Form(default=None),
        font_family: str | None = Form(default=None),
    ) -> dict[str, object]:
        request = _apply_runtime_defaults(
            await _parse_translation_request(
                file=file,
                target_lang=target_lang,
                source_lang=source_lang,
                extra_context=extra_context,
                max_upload_bytes=settings.max_upload_bytes,
                allow_v2_languages=True,
                ocr_retry=ocr_retry,
                glossary_raw=glossary,
                inpaint_model=inpaint_model,
                font_family=font_family,
            )
        )
        request = replace(request, capture_debug_layers=True)
        try:
            with pipeline_lock:
                result = active_pipeline.translate(request)
        except InvalidPageError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except TranslationPipelineError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

        def _b64_png(data: bytes) -> str:
            return "data:image/png;base64," + base64.b64encode(data).decode("ascii")

        dbg = result.debug_artifacts
        return {
            "detected_source_lang": result.detected_source_lang,
            "text_block_count": result.text_block_count,
            "inpaint_model": result.inpaint_model,
            "font_family": result.font_family,
            "final_png": _b64_png(result.png_bytes),
            "boxes_png": _b64_png(dbg.boxes_png) if dbg else None,
            "mask_png": _b64_png(dbg.mask_png) if dbg else None,
            "cleaned_png": _b64_png(dbg.cleaned_png) if dbg else None,
            "blocks": list(dbg.blocks) if dbg else [],
        }

    @app.get("/v2/workflows/capabilities", summary="List supported workflow sources and destinations")
    def workflow_capabilities(_: None = Depends(_require_api_token)) -> dict[str, object]:
        return active_workflows.capabilities()

    @app.post("/v2/workflows/test-source", summary="Dry-run workflow source discovery")
    def test_workflow_source(
        payload: WorkflowUpsertRequest,
        _: None = Depends(_require_api_token),
    ) -> dict[str, object]:
        try:
            return active_workflows.test_source(payload.model_dump())
        except (ValueError, RuntimeError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/v2/workflows/{workflow_id}/toggle", summary="Enable or disable a workflow schedule")
    def toggle_workflow(
        workflow_id: str,
        _: None = Depends(_require_api_token),
    ) -> dict[str, object]:
        existing = active_workflows.get_workflow(workflow_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="workflow not found")
        payload = _workflow_dict(existing)
        payload["enabled"] = not existing.enabled
        updated = active_workflows.upsert_workflow(payload, workflow_id=workflow_id)
        return _workflow_dict(updated)

    @app.get("/v2/workflows", summary="List saved workflows and recent runs")
    def list_workflows(_: None = Depends(_require_api_token)) -> dict[str, object]:
        return {
            "workflows": [_workflow_dict(wf) for wf in active_workflows.list_workflows()],
            "runs": [_workflow_run_dict(run) for run in active_workflows.list_runs()],
        }

    @app.post("/v2/workflows", status_code=201, summary="Create or update a workflow definition")
    def save_workflow(
        payload: WorkflowUpsertRequest,
        _: None = Depends(_require_api_token),
    ) -> dict[str, object]:
        try:
            wf = active_workflows.upsert_workflow(
                payload.model_dump(),
                workflow_id=payload.workflow_id,
            )
        except (ValueError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _workflow_dict(wf)

    @app.delete("/v2/workflows/{workflow_id}", summary="Delete a saved workflow")
    def delete_workflow(
        workflow_id: str, _: None = Depends(_require_api_token)
    ) -> dict[str, object]:
        if not active_workflows.delete_workflow(workflow_id):
            raise HTTPException(status_code=404, detail="workflow not found")
        return {"workflow_id": workflow_id, "deleted": True}

    @app.post("/v2/workflows/{workflow_id}/run", status_code=202, summary="Run a saved workflow")
    def run_workflow(
        workflow_id: str, _: None = Depends(_require_api_token)
    ) -> dict[str, object]:
        try:
            run = active_workflows.submit_run(workflow_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="workflow not found") from exc
        except JobQueueFullError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return _workflow_run_dict(run)

    @app.get("/v2/workflows/runs/{run_id}", summary="Get workflow run status, pages, and logs")
    def get_workflow_run(
        run_id: str, _: None = Depends(_require_api_token)
    ) -> dict[str, object]:
        run = active_workflows.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="workflow run not found")
        return _workflow_run_dict(run)

    @app.get(
        "/v2/workflows/runs/{run_id}/result",
        response_class=Response,
        summary="Download archive produced by a workflow run",
    )
    def get_workflow_run_result(
        run_id: str, _: None = Depends(_require_api_token)
    ) -> Response:
        run = active_workflows.get_run(run_id, include_bytes=True)
        if run is None:
            raise HTTPException(status_code=404, detail="workflow run not found")
        if run.status in {"queued", "running", "cancelled"}:
            raise HTTPException(status_code=409, detail=f"workflow run is {run.status}")
        if run.archive_bytes is None:
            raise HTTPException(
                status_code=404,
                detail="no downloadable archive for this workflow run",
            )
        ext = run.archive_format or "zip"
        return Response(
            content=run.archive_bytes,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="workflow-{run.run_id[:8]}.{ext}"',
                "X-Completed-Pages": str(run.completed_pages),
                "X-Failed-Pages": str(run.failed_pages),
            },
        )

    @app.delete("/v2/workflows/runs/{run_id}", summary="Cancel or remove a workflow run")
    def delete_workflow_run(
        run_id: str, _: None = Depends(_require_api_token)
    ) -> dict[str, object]:
        run = active_workflows.cancel_or_delete_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="workflow run not found")
        return _workflow_run_dict(run)

    return app


app = create_app()

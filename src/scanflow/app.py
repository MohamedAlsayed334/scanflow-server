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


def create_app(
    config: Config | None = None, *, pipeline: TranslationPipeline | None = None
) -> FastAPI:
    """Build the FastAPI application and its Page translation endpoint."""
    settings = config or Config.from_env()
    active_pipeline = pipeline or TranslationPipeline(settings)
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
        if (
            file is None
            or target_lang not in SUPPORTED_TARGET_LANGS
            or (source_lang is not None and source_lang not in SUPPORTED_SOURCE_LANGS)
        ):
            raise HTTPException(status_code=400, detail="invalid Page translation request")

        page_bytes = await file.read(settings.max_upload_bytes + 1)
        if not _valid_page_upload(page_bytes, settings.max_upload_bytes):
            raise HTTPException(status_code=400, detail="invalid Page upload")
        try:
            result = active_pipeline.translate(
                TranslationRequest(
                    page_bytes=page_bytes,
                    target_lang=target_lang,
                    source_lang=source_lang,
                    extra_context=extra_context or None,
                )
            )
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

    return app


app = create_app()

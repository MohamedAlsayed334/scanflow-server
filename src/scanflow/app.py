from __future__ import annotations

from contextlib import suppress
from io import BytesIO

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse, Response
from PIL import Image, UnidentifiedImageError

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
    app = FastAPI(title="scanflow-server", version="0.1.0")
    app.state.config = settings
    app.state.pipeline = active_pipeline

    @app.get("/health")
    def health() -> JSONResponse:
        configured = _provider_is_configured(settings)
        body = {
            "status": "ok" if configured else "unavailable",
            "models": "not_loaded",
            "provider": "configured" if configured else "unconfigured",
        }
        return JSONResponse(body, status_code=200 if configured else 503)

    @app.post("/translate-image")
    async def translate_image(
        file: UploadFile | None = File(default=None),
        target_lang: str | None = Form(default=None),
        source_lang: str | None = Form(default=None),
        extra_context: str | None = Form(default=None),
    ) -> Response:
        if (
            file is None
            or target_lang not in SUPPORTED_TARGET_LANGS
            or (
                source_lang is not None and source_lang not in SUPPORTED_SOURCE_LANGS
            )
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

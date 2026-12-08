from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from scanflow.api.deps import get_runtime, require_api_token
from scanflow.api.schemas.common import HealthResponse
from scanflow.inpainting import SUPPORTED_INPAINT_MODELS
from scanflow.languages import (
    SUPPORTED_SOURCE_LANGS,
    SUPPORTED_TARGET_LANGS,
    V2_SUPPORTED_SOURCE_LANGS,
    V2_SUPPORTED_TARGET_LANGS,
)
from scanflow.rendering.fonts import list_font_presets
from scanflow.translation import load_translator
from contextlib import suppress

router = APIRouter()


def _provider_is_configured(runtime) -> bool:
    translator = None
    try:
        translator = load_translator(runtime.settings)
        return translator.is_configured()
    except Exception:
        return False
    finally:
        if translator is not None:
            with suppress(Exception):
                close = getattr(translator, "close", None)
                if callable(close):
                    close()


@router.get("/v2/info", summary="Report server capabilities, models, languages, and font presets")
def server_info(runtime=Depends(get_runtime)) -> dict[str, object]:
    settings = runtime.settings
    saved = runtime.storage.get_settings()
    return {
        "version": "0.1.0",
        "auth_required": runtime.api_token_required,
        "api_token_required": runtime.api_token_required,
        "admin_auth_required": runtime.admin_password_expected is not None,
        "admin_login_mode": (
            "admin_password"
            if settings.admin_password is not None
            else "api_token"
            if runtime.api_token_expected is not None
            else "open"
        ),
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
        "custom_fonts": runtime.storage.list_custom_fonts(),
        "cors_allow_origins": list(settings.cors_allow_origins),
        "max_upload_bytes": settings.max_upload_bytes,
        "max_batch_pages": settings.max_batch_pages,
        "max_batch_bytes": settings.max_batch_bytes,
        "request_timeout_seconds": settings.request_timeout_seconds,
    }


@router.get("/v2/auth/verify", summary="Verify API token for the Admin UI", responses={401: {"description": "Missing or invalid API token."}})
def verify_auth(_: None = Depends(require_api_token), runtime=Depends(get_runtime)) -> dict[str, bool]:
    return {"authenticated": True, "auth_required": runtime.api_token_required}


@router.get("/health", response_model=HealthResponse, summary="Report service readiness", responses={503: {"model": HealthResponse, "description": "The configured translator provider is not ready."}})
def health(runtime=Depends(get_runtime)) -> JSONResponse:
    configured = _provider_is_configured(runtime)
    body = {
        "status": "ok" if configured else "unavailable",
        "models": "not_loaded",
        "provider": "configured" if configured else "unconfigured",
    }
    return JSONResponse(body, status_code=200 if configured else 503)

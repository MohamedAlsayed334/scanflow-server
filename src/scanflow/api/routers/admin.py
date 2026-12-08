from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from scanflow.api.deps import (
    _secrets_match,
    admin_login_mode,
    admin_login_response,
    admin_session_is_valid,
    get_runtime,
    require_admin_session,
)
from scanflow.api.schemas.common import (
    AdminLoginRequest,
    AdminTokenVerifyRequest,
    RuntimeSettingsUpdateRequest,
    TokenCreateRequest,
)
from scanflow.rendering.fonts import list_font_presets

router = APIRouter()


@router.post("/admin/login", include_in_schema=False)
def admin_login(payload: AdminLoginRequest, request: Request) -> JSONResponse:
    runtime = get_runtime(request)
    expected = runtime.admin_password_expected or runtime.api_token_expected
    if expected is not None and not _secrets_match(payload.password, expected):
        raise HTTPException(status_code=401, detail="invalid admin password")
    return admin_login_response(request)


@router.post("/admin/logout", include_in_schema=False)
def admin_logout(request: Request) -> JSONResponse:
    runtime = get_runtime(request)
    response = JSONResponse({"authenticated": False})
    response.delete_cookie(key=runtime.admin_session_cookie, path="/")
    return response


@router.get("/admin/session", include_in_schema=False)
def admin_session(request: Request) -> dict[str, object]:
    runtime = get_runtime(request)
    return {
        "authenticated": admin_session_is_valid(request) or runtime.admin_password_expected is None,
        "admin_auth_required": runtime.admin_password_expected is not None,
        "api_token_required": runtime.api_token_required,
        "login_mode": admin_login_mode(request),
        "session_ttl_seconds": runtime.settings.admin_session_ttl_seconds,
    }


@router.get("/admin/api-token", include_in_schema=False)
def admin_api_token(request: Request, _: None = Depends(require_admin_session)) -> JSONResponse:
    runtime = get_runtime(request)
    return JSONResponse(
        {
            "configured": runtime.api_token_expected is not None,
            "api_token": runtime.api_token_expected,
        }
    )


@router.post("/admin/api-token/verify", include_in_schema=False)
def admin_verify_api_token(
    payload: AdminTokenVerifyRequest,
    request: Request,
    _: None = Depends(require_admin_session),
) -> dict[str, bool]:
    runtime = get_runtime(request)
    candidate = payload.token.strip()
    valid = False
    if candidate:
        if runtime.api_token_expected is not None and _secrets_match(candidate, runtime.api_token_expected):
            valid = True
        else:
            valid = runtime.storage.is_api_token_valid(candidate)
    return {"valid": valid}


@router.get("/admin/tokens", include_in_schema=False)
def admin_list_tokens(request: Request):
    if _wants_html(request):
        spa = _spa_file()
        if spa is not None:
            return spa
    require_admin_session(request)
    runtime = get_runtime(request)
    return JSONResponse(
        {
            "api_token_required": runtime.api_token_required,
            "env_token_configured": runtime.api_token_expected is not None,
            "tokens": runtime.storage.list_api_tokens(),
        }
    )


@router.post("/admin/tokens", status_code=201, include_in_schema=False)
def admin_create_token(
    payload: TokenCreateRequest,
    request: Request,
    _: None = Depends(require_admin_session),
) -> dict[str, object]:
    runtime = get_runtime(request)
    return runtime.storage.create_api_token(payload.name)


@router.delete("/admin/tokens/{token_id}", include_in_schema=False)
def admin_delete_token(
    token_id: str,
    request: Request,
    _: None = Depends(require_admin_session),
) -> dict[str, object]:
    runtime = get_runtime(request)
    if not runtime.storage.delete_api_token(token_id):
        raise HTTPException(status_code=404, detail="token not found")
    return {"deleted": True, "id": token_id}


def _wants_html(request: Request) -> bool:
    accept = (request.headers.get("accept") or "")
    # Browser navigation prefers HTML; API/fetch clients request JSON or */*.
    if "application/json" in accept:
        return False
    return "text/html" in accept


def _spa_file():
    from fastapi.responses import FileResponse
    from scanflow.app import _resolve_public_dir
    public_dir = _resolve_public_dir()
    if public_dir is None:
        return None
    return FileResponse(public_dir / "index.html")


@router.get("/admin/settings", include_in_schema=False)
def admin_get_settings(request: Request):
    # Serve SPA for browser navigation; serve JSON for API clients.
    if _wants_html(request):
        spa = _spa_file()
        if spa is not None:
            return spa
    require_admin_session(request)
    runtime = get_runtime(request)
    current = runtime.storage.get_settings()
    return {
        "default_inpaint_model": current.get("default_inpaint_model", runtime.settings.inpaint_model),
        "auto_text_color": current.get("auto_text_color", runtime.settings.auto_text_color),
        "ocr_retry_enabled": current.get("ocr_retry_enabled", runtime.settings.ocr_retry_enabled),
        "default_fonts_by_lang": current.get("default_fonts_by_lang", {}),
    }


@router.put("/admin/settings", include_in_schema=False)
def admin_update_settings(
    payload: RuntimeSettingsUpdateRequest,
    request: Request,
    _: None = Depends(require_admin_session),
) -> dict[str, object]:
    runtime = get_runtime(request)
    updates: dict[str, object] = {}
    if payload.default_inpaint_model is not None:
        updates["default_inpaint_model"] = payload.default_inpaint_model
    if payload.auto_text_color is not None:
        updates["auto_text_color"] = bool(payload.auto_text_color)
    if payload.ocr_retry_enabled is not None:
        updates["ocr_retry_enabled"] = bool(payload.ocr_retry_enabled)
    if payload.default_fonts_by_lang is not None:
        cleaned: dict[str, str] = {}
        for lang, family in payload.default_fonts_by_lang.items():
            lang_key = str(lang).strip().lower()
            fam = str(family).strip()
            if not lang_key or not fam:
                continue
            allowed = {p["family"] for p in list_font_presets()}
            if fam not in allowed and not fam.startswith("custom:"):
                raise HTTPException(status_code=400, detail=f"unknown font family: {fam}")
            cleaned[lang_key] = fam
        updates["default_fonts_by_lang"] = cleaned

    try:
        merged = runtime.storage.update_settings(updates)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "default_inpaint_model": merged.get("default_inpaint_model"),
        "auto_text_color": merged.get("auto_text_color"),
        "ocr_retry_enabled": merged.get("ocr_retry_enabled"),
        "default_fonts_by_lang": merged.get("default_fonts_by_lang", {}),
    }

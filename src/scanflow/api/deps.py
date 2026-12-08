from __future__ import annotations

import hmac
import secrets
import time
from typing import Any

from fastapi import HTTPException, Request, Security
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from scanflow.pipeline.translation_pipeline import TranslationRequest

api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)
bearer_scheme = HTTPBearer(auto_error=False)


def _secrets_match(provided: str, expected: str) -> bool:
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def get_runtime(request: Request) -> Any:
    return request.app.state.runtime


def issue_admin_session(request: Request) -> str:
    runtime = get_runtime(request)
    settings = runtime.settings
    ttl = int(settings.admin_session_ttl_seconds)
    expires = int(time.time()) + ttl
    nonce = secrets.token_urlsafe(16)
    message = f"v1:{expires}:{nonce}".encode("utf-8")
    signature = hmac.new(
        runtime.admin_password_expected.encode("utf-8"),
        message,
        digestmod="sha256",
    ).hexdigest()
    return f"v1.{expires}.{nonce}.{signature}"


def admin_session_is_valid(request: Request) -> bool:
    runtime = get_runtime(request)
    token = request.cookies.get(runtime.admin_session_cookie)
    expected_password = runtime.admin_password_expected
    if not token or not expected_password:
        return False
    parts = token.split(".", 3)
    if len(parts) != 4 or parts[0] != "v1":
        return False
    _, expires_raw, nonce, signature = parts
    if not expires_raw.isdigit() or not nonce or not signature:
        return False
    expires = int(expires_raw)
    if expires <= int(time.time()):
        return False
    message = f"v1:{expires}:{nonce}".encode("utf-8")
    expected_signature = hmac.new(
        expected_password.encode("utf-8"),
        message,
        digestmod="sha256",
    ).hexdigest()
    return hmac.compare_digest(signature, expected_signature)


def require_admin_session(request: Request) -> None:
    runtime = get_runtime(request)
    if runtime.admin_password_expected is None:
        return
    if admin_session_is_valid(request):
        return
    raise HTTPException(status_code=401, detail="admin authentication required")


def admin_login_mode(request: Request) -> str:
    runtime = get_runtime(request)
    if runtime.settings.admin_password is not None:
        return "admin_password"
    if runtime.api_token_expected is not None:
        return "api_token"
    return "open"


def cookie_is_secure(request: Request) -> bool:
    forwarded_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip()
    return request.url.scheme == "https" or forwarded_proto == "https"


def is_valid_api_token(request: Request, candidate: str) -> bool:
    runtime = get_runtime(request)
    if runtime.api_token_expected is not None and _secrets_match(candidate, runtime.api_token_expected):
        return True
    return runtime.storage.is_api_token_valid(candidate)


def apply_runtime_defaults(request: Request, req: TranslationRequest) -> TranslationRequest:
    runtime = get_runtime(request)
    saved = runtime.storage.get_settings()
    inpaint_model = req.inpaint_model or saved.get("default_inpaint_model") or runtime.settings.inpaint_model
    ocr_retry = runtime.settings.ocr_retry_enabled if req.ocr_retry is None else req.ocr_retry
    if req.ocr_retry is None:
        ocr_retry = bool(saved.get("ocr_retry_enabled", runtime.settings.ocr_retry_enabled))
    font_family = req.font_family
    if not font_family and req.target_lang:
        defaults = saved.get("default_fonts_by_lang") or {}
        if isinstance(defaults, dict):
            font_family = defaults.get(req.target_lang)
    if font_family == "auto":
        font_family = None
    return TranslationRequest(
        page_bytes=req.page_bytes,
        target_lang=req.target_lang,
        source_lang=req.source_lang,
        extra_context=req.extra_context,
        ocr_retry=ocr_retry,
        allow_v2_languages=req.allow_v2_languages,
        glossary=req.glossary,
        inpaint_model=inpaint_model,
        font_family=font_family,
        capture_debug_layers=req.capture_debug_layers,
    )


def admin_login_response(request: Request) -> JSONResponse:
    response = JSONResponse({"authenticated": True, "login_mode": admin_login_mode(request)})
    runtime = get_runtime(request)
    if runtime.admin_password_expected is not None:
        response.set_cookie(
            key=runtime.admin_session_cookie,
            value=issue_admin_session(request),
            max_age=int(runtime.settings.admin_session_ttl_seconds),
            httponly=True,
            samesite="lax",
            secure=cookie_is_secure(request),
            path="/",
        )
    return response


def require_api_token(
    request: Request,
    api_key: str | None = Security(api_key_header),
    bearer: HTTPAuthorizationCredentials | None = Security(bearer_scheme),
) -> None:
    runtime = get_runtime(request)
    if runtime.admin_password_expected is not None and admin_session_is_valid(request):
        return
    if not runtime.api_token_required:
        return
    candidates = [api_key]
    if bearer is not None and bearer.scheme.lower() == "bearer":
        candidates.append(bearer.credentials)
    for candidate in candidates:
        if isinstance(candidate, str) and candidate and is_valid_api_token(request, candidate):
            runtime.storage.touch_api_token(candidate)
            return
    raise HTTPException(status_code=401, detail="invalid or missing API token", headers={"WWW-Authenticate": "Bearer"})

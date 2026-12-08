from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response

from scanflow.api.deps import get_runtime, require_api_token
from scanflow.rendering.fonts import (
    delete_custom_font_file,
    install_custom_font_bytes,
    list_font_presets,
    render_font_preview_png,
)

router = APIRouter()


@router.get("/v2/fonts", summary="List built-in preset fonts and uploaded custom fonts")
def list_fonts(request: Request, _: None = Depends(require_api_token)) -> dict[str, object]:
    runtime = get_runtime(request)
    saved = runtime.storage.get_settings()
    return {
        "presets": list_font_presets(),
        "custom": runtime.storage.list_custom_fonts(),
        "defaults": saved.get("default_fonts_by_lang", {}),
    }


@router.post("/v2/fonts/upload", status_code=201, summary="Upload a custom .ttf or .otf font")
async def upload_font(
    request: Request,
    _: None = Depends(require_api_token),
    file: UploadFile | None = File(default=None),
    scripts: str = Form(default="ar,en"),
) -> dict[str, object]:
    if file is None:
        raise HTTPException(status_code=400, detail="font file is required")
    runtime = get_runtime(request)
    data = await file.read(25 * 1024 * 1024 + 1)
    try:
        family, saved_filename = install_custom_font_bytes(
            file.filename or "font.ttf",
            data,
            model_dir=runtime.settings.model_dir,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    parsed_scripts = [s.strip().lower() for s in scripts.split(",") if s.strip()] or ["ar", "en"]
    return runtime.storage.add_custom_font(family=family, filename=saved_filename, scripts=parsed_scripts)


@router.delete("/v2/fonts/{font_id}", summary="Delete an uploaded custom font")
def delete_font(font_id: str, request: Request, _: None = Depends(require_api_token)) -> dict[str, object]:
    runtime = get_runtime(request)
    removed = runtime.storage.delete_custom_font(font_id)
    if removed is None:
        raise HTTPException(status_code=404, detail="font not found")
    delete_custom_font_file(removed["filename"], model_dir=runtime.settings.model_dir)
    return {"id": font_id, "deleted": True}


@router.get("/v2/fonts/preview", response_class=Response, summary="Render a font preview PNG")
def preview_font(
    request: Request,
    family: str = "",
    target_lang: str = "ar",
    text: str = "",
    _: None = Depends(require_api_token),
) -> Response:
    runtime = get_runtime(request)
    try:
        png = render_font_preview_png(family, text, target_lang=target_lang, model_dir=runtime.settings.model_dir)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return Response(content=png, media_type="image/png")

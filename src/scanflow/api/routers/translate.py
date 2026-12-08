from __future__ import annotations

from dataclasses import replace

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response

from scanflow.api.deps import apply_runtime_defaults, get_runtime, require_api_token
from scanflow.api.helpers import b64_png, parse_translation_request
from scanflow.detection.page_detection import InvalidPageError
from scanflow.inpainting import SUPPORTED_INPAINT_MODELS
from scanflow.languages import SUPPORTED_SOURCE_LANGS, SUPPORTED_TARGET_LANGS
from scanflow.pipeline.translation_pipeline import TranslationPipelineError

router = APIRouter()


@router.post("/translate-image", response_class=Response, summary="Translate a Page image")
async def translate_image(
    request: Request,
    _: None = Depends(require_api_token),
    file: UploadFile | None = File(default=None, description="The Page image to translate."),
    target_lang: str | None = Form(default=None),
    source_lang: str | None = Form(default=None),
    extra_context: str | None = Form(default=None),
    inpaint_model: str | None = Form(default=None),
    font_family: str | None = Form(default=None),
) -> Response:
    runtime = get_runtime(request)
    settings = runtime.settings
    req = apply_runtime_defaults(
        request,
        await parse_translation_request(
            file=file,
            target_lang=target_lang,
            source_lang=source_lang,
            extra_context=extra_context,
            max_upload_bytes=settings.max_upload_bytes,
            supported_source_langs=SUPPORTED_SOURCE_LANGS,
            supported_target_langs=SUPPORTED_TARGET_LANGS,
            allow_v2_languages=False,
            inpaint_model=inpaint_model,
            font_family=font_family,
            supported_inpaint_models=SUPPORTED_INPAINT_MODELS,
        ),
    )
    try:
        result = runtime.pipeline.translate(req)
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
    return Response(content=result.png_bytes, media_type="image/png", headers=headers)


@router.post("/v2/debug/inspect", summary="Translate a Page and return intermediate detection, mask, and clean layers")
async def inspect_translation_layers(
    request: Request,
    _: None = Depends(require_api_token),
    file: UploadFile | None = File(default=None),
    target_lang: str | None = Form(default=None),
    source_lang: str | None = Form(default=None),
    extra_context: str | None = Form(default=None),
    ocr_retry: bool | None = Form(default=None),
    glossary: str | None = Form(default=None),
    inpaint_model: str | None = Form(default=None),
    font_family: str | None = Form(default=None),
) -> dict[str, object]:
    runtime = get_runtime(request)
    settings = runtime.settings
    req = apply_runtime_defaults(
        request,
        await parse_translation_request(
            file=file,
            target_lang=target_lang,
            source_lang=source_lang,
            extra_context=extra_context,
            max_upload_bytes=settings.max_upload_bytes,
            supported_source_langs=SUPPORTED_SOURCE_LANGS,
            supported_target_langs=SUPPORTED_TARGET_LANGS,
            allow_v2_languages=True,
            ocr_retry=ocr_retry,
            glossary_raw=glossary,
            inpaint_model=inpaint_model,
            font_family=font_family,
            supported_inpaint_models=SUPPORTED_INPAINT_MODELS,
        ),
    )
    req = replace(req, capture_debug_layers=True)
    try:
        with runtime.pipeline_lock:
            result = runtime.pipeline.translate(req)
    except InvalidPageError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except TranslationPipelineError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    dbg = result.debug_artifacts
    return {
        "detected_source_lang": result.detected_source_lang,
        "text_block_count": result.text_block_count,
        "inpaint_model": result.inpaint_model,
        "font_family": result.font_family,
        "final_png": b64_png(result.png_bytes),
        "boxes_png": b64_png(dbg.boxes_png) if dbg else None,
        "mask_png": b64_png(dbg.mask_png) if dbg else None,
        "cleaned_png": b64_png(dbg.cleaned_png) if dbg else None,
        "blocks": list(dbg.blocks) if dbg else [],
    }

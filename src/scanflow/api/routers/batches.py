from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response

from scanflow.api.deps import apply_runtime_defaults, get_runtime, require_api_token
from scanflow.api.helpers import batch_status_response, parse_glossary_json, valid_page_upload
from scanflow.api.schemas.common import BatchDeleteResponse, BatchStatusResponse, BatchSubmittedResponse
from scanflow.batches import BatchPageInput, extract_pages_from_archive
from scanflow.inpainting import SUPPORTED_INPAINT_MODELS
from scanflow.jobs import JobQueueFullError
from scanflow.languages import V2_SUPPORTED_SOURCE_LANGS, V2_SUPPORTED_TARGET_LANGS
from scanflow.pipeline.translation_pipeline import TranslationRequest

router = APIRouter()


@router.post("/v2/batches", status_code=202, response_model=BatchSubmittedResponse, summary="Enqueue a multi-Page or .zip/.cbz batch translation job")
async def submit_batch(
    request: Request,
    _: None = Depends(require_api_token),
    files: list[UploadFile] | None = File(default=None),
    archive: UploadFile | None = File(default=None),
    target_lang: str | None = Form(default=None),
    source_lang: str | None = Form(default=None),
    extra_context: str | None = Form(default=None),
    fail_fast: bool = Form(default=False),
    output_format: str = Form(default="zip"),
    ocr_retry: bool | None = Form(default=None),
    glossary: str | None = Form(default=None),
    inpaint_model: str | None = Form(default=None),
    font_family: str | None = Form(default=None),
) -> BatchSubmittedResponse:
    runtime = get_runtime(request)
    settings = runtime.settings
    clean_inpaint = inpaint_model.strip().lower() if inpaint_model else None
    if (
        target_lang not in V2_SUPPORTED_TARGET_LANGS
        or (source_lang is not None and source_lang not in V2_SUPPORTED_SOURCE_LANGS)
        or output_format not in {"zip", "cbz"}
        or (clean_inpaint is not None and clean_inpaint not in SUPPORTED_INPAINT_MODELS)
    ):
        raise HTTPException(status_code=400, detail="invalid batch translation request")
    parsed_glossary = parse_glossary_json(glossary)
    clean_font = (font_family or "").strip() or None

    upload_files = [f for f in (files or []) if f is not None]
    if (bool(upload_files) and archive is not None) or (not upload_files and archive is None):
        raise HTTPException(status_code=400, detail="supply either 'files' or a single '.zip'/'.cbz' 'archive'")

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
                validate_page_fn=valid_page_upload,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    else:
        if len(upload_files) > settings.max_batch_pages:
            raise HTTPException(status_code=400, detail=f"batch exceeds maximum of {settings.max_batch_pages} Pages")
        total_bytes = 0
        for idx, item in enumerate(upload_files):
            data = await item.read(settings.max_upload_bytes + 1)
            total_bytes += len(data)
            if total_bytes > settings.max_batch_bytes or not valid_page_upload(data, settings.max_upload_bytes):
                raise HTTPException(status_code=400, detail="invalid Page upload in batch")
            filename = item.filename or f"page_{idx + 1:03d}.png"
            pages.append(BatchPageInput(filename=filename, page_bytes=data))

    resolved_defaults = apply_runtime_defaults(
        request,
        TranslationRequest(
            page_bytes=b"",
            target_lang=target_lang,
            source_lang=source_lang,
            ocr_retry=ocr_retry,
            inpaint_model=clean_inpaint,
            font_family=clean_font,
        ),
    )
    try:
        batch = runtime.batches.submit(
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


@router.get("/v2/batches/{batch_id}", response_model=BatchStatusResponse, summary="Get batch translation progress and per-Page status")
def get_batch_status(batch_id: str, request: Request, _: None = Depends(require_api_token)) -> BatchStatusResponse:
    batch = get_runtime(request).batches.get(batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail="batch not found")
    return batch_status_response(batch)


@router.get("/v2/batches/{batch_id}/result", response_class=Response, summary="Download translated batch archive (.zip or .cbz)")
def get_batch_result(batch_id: str, request: Request, _: None = Depends(require_api_token)) -> Response:
    batch = get_runtime(request).batches.get(batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail="batch not found")
    if batch.status in {"queued", "running", "cancelled"}:
        raise HTTPException(status_code=409, detail=f"batch is {batch.status}")
    if batch.status == "failed" or batch.archive_bytes is None:
        raise HTTPException(status_code=batch.error_status_code or 500, detail=batch.error or "batch translation failed")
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


@router.delete("/v2/batches/{batch_id}", response_model=BatchDeleteResponse, summary="Cancel a queued/running batch or delete a finished batch")
def delete_batch(batch_id: str, request: Request, _: None = Depends(require_api_token)) -> BatchDeleteResponse:
    batch = get_runtime(request).batches.cancel_or_delete(batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail="batch not found")
    return BatchDeleteResponse(batch_id=batch.batch_id, status=batch.status)


@router.get("/v2/batches", summary="List recent and active batch translation jobs")
def list_batches(request: Request, _: None = Depends(require_api_token)) -> dict[str, object]:
    runtime = get_runtime(request)
    return {"batches": [batch_status_response(batch).model_dump() for batch in runtime.batches.list_batches()]}

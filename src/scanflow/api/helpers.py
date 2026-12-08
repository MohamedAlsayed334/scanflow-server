from __future__ import annotations

import base64
import json
from io import BytesIO

from fastapi import HTTPException, UploadFile
from PIL import Image, UnidentifiedImageError

from scanflow.batches import BatchRecord
from scanflow.detection.page_detection import SUPPORTED_PAGE_FORMATS
from scanflow.jobs import JobRecord
from scanflow.pipeline.translation_pipeline import TranslationRequest
from scanflow.workflows import WorkflowDefinition, WorkflowRunRecord
from scanflow.api.schemas.common import BatchPageStatusResponse, BatchStatusResponse, JobStatusResponse


def valid_page_upload(data: bytes, max_upload_bytes: int) -> bool:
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


def parse_glossary_json(raw: str | None) -> dict[str, str] | None:
    if raw is None or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="glossary must be a JSON object") from exc
    if not isinstance(parsed, dict):
        raise HTTPException(status_code=400, detail="glossary must be a JSON object")
    result: dict[str, str] = {}
    for key, value in parsed.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise HTTPException(status_code=400, detail="glossary keys and values must be strings")
        k = key.strip()
        v = value.strip()
        if k and v:
            result[k] = v
    return result or None


async def parse_translation_request(
    *,
    file: UploadFile | None,
    target_lang: str | None,
    source_lang: str | None,
    extra_context: str | None,
    max_upload_bytes: int,
    supported_source_langs: set[str],
    supported_target_langs: set[str],
    allow_v2_languages: bool = False,
    ocr_retry: bool | None = None,
    glossary_raw: str | None = None,
    inpaint_model: str | None = None,
    font_family: str | None = None,
    supported_inpaint_models: set[str],
) -> TranslationRequest:
    from scanflow.languages import V2_SUPPORTED_SOURCE_LANGS, V2_SUPPORTED_TARGET_LANGS

    src_allowed = V2_SUPPORTED_SOURCE_LANGS if allow_v2_languages else supported_source_langs
    tgt_allowed = V2_SUPPORTED_TARGET_LANGS if allow_v2_languages else supported_target_langs
    clean_inpaint = inpaint_model.strip().lower() if inpaint_model else None
    clean_font = (font_family or "").strip() or None
    if (
        target_lang not in tgt_allowed
        or (source_lang is not None and source_lang not in src_allowed)
        or file is None
        or (clean_inpaint is not None and clean_inpaint not in supported_inpaint_models)
    ):
        raise HTTPException(status_code=400, detail="invalid translation request")

    page_bytes = await file.read(max_upload_bytes + 1)
    if not valid_page_upload(page_bytes, max_upload_bytes):
        raise HTTPException(status_code=400, detail="invalid Page upload")

    glossary = parse_glossary_json(glossary_raw)

    return TranslationRequest(
        page_bytes=page_bytes,
        target_lang=target_lang,
        source_lang=source_lang,
        extra_context=extra_context or None,
        ocr_retry=ocr_retry,
        allow_v2_languages=allow_v2_languages,
        glossary=glossary,
        inpaint_model=clean_inpaint,
        font_family=clean_font,
    )


def job_status_response(job: JobRecord) -> JobStatusResponse:
    result_url = f"/v2/jobs/{job.job_id}/result" if job.status == "completed" else None
    return JobStatusResponse(
        job_id=job.job_id,
        status=job.status,
        stage=job.stage,
        created_at=job.created_at,
        updated_at=job.updated_at,
        error=job.error,
        detected_source_lang=job.detected_source_lang,
        text_block_count=job.text_block_count,
        result_url=result_url,
    )


def batch_status_response(batch: BatchRecord) -> BatchStatusResponse:
    result_url = f"/v2/batches/{batch.batch_id}/result" if batch.status == "completed" else None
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
        result_url=result_url,
    )


def workflow_dict(wf: WorkflowDefinition) -> dict[str, object]:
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


def workflow_run_dict(run: WorkflowRunRecord) -> dict[str, object]:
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


def b64_png(data: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(data).decode("ascii")

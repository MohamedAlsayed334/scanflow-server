from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response

from scanflow.api.deps import apply_runtime_defaults, get_runtime, require_api_token
from scanflow.api.helpers import job_status_response, parse_translation_request
from scanflow.api.schemas.common import JobDeleteResponse, JobStatusResponse, JobSubmittedResponse
from scanflow.detection.page_detection import InvalidPageError
from scanflow.inpainting import SUPPORTED_INPAINT_MODELS
from scanflow.jobs import JobQueueFullError
from scanflow.languages import SUPPORTED_SOURCE_LANGS, SUPPORTED_TARGET_LANGS

router = APIRouter()


@router.post("/v2/jobs", status_code=202, response_model=JobSubmittedResponse, summary="Enqueue an async Page translation job")
async def submit_job(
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
) -> JobSubmittedResponse:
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
    try:
        job = runtime.jobs.submit(req)
    except InvalidPageError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except JobQueueFullError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return JobSubmittedResponse(
        job_id=job.job_id,
        status=job.status,
        status_url=f"/v2/jobs/{job.job_id}",
        result_url=f"/v2/jobs/{job.job_id}/result",
    )


@router.get("/v2/jobs/{job_id}", response_model=JobStatusResponse, summary="Get async Page translation job status")
def get_job_status(job_id: str, request: Request, _: None = Depends(require_api_token)) -> JobStatusResponse:
    job = get_runtime(request).jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    return job_status_response(job)


@router.get("/v2/jobs/{job_id}/result", response_class=Response, summary="Fetch completed async Page translation PNG")
def get_job_result(job_id: str, request: Request, _: None = Depends(require_api_token)) -> Response:
    job = get_runtime(request).jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    if job.status in {"queued", "running", "cancelled"}:
        raise HTTPException(status_code=409, detail=f"job is {job.status}")
    if job.status == "failed":
        raise HTTPException(status_code=job.error_status_code or 500, detail=job.error or "Page translation failed")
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
    return Response(content=job.png_bytes, media_type="image/png", headers=result_headers)


@router.delete("/v2/jobs/{job_id}", response_model=JobDeleteResponse, summary="Cancel a queued job or delete a finished job")
def delete_job(job_id: str, request: Request, _: None = Depends(require_api_token)) -> JobDeleteResponse:
    job = get_runtime(request).jobs.cancel_or_delete(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    return JobDeleteResponse(job_id=job.job_id, status=job.status)


@router.get("/v2/jobs", summary="List recent and active async Page translation jobs")
def list_jobs(request: Request, _: None = Depends(require_api_token)) -> dict[str, object]:
    runtime = get_runtime(request)
    return {"jobs": [job_status_response(job).model_dump() for job in runtime.jobs.list_jobs()]}

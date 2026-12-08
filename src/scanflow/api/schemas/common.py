from __future__ import annotations

from pydantic import BaseModel


class HealthResponse(BaseModel):
    status: str
    models: str
    provider: str


class JobSubmittedResponse(BaseModel):
    job_id: str
    status: str
    status_url: str
    result_url: str


class JobStatusResponse(BaseModel):
    job_id: str
    status: str
    stage: str
    created_at: str
    updated_at: str
    error: str | None = None
    detected_source_lang: str | None = None
    text_block_count: int | None = None
    result_url: str | None = None


class JobDeleteResponse(BaseModel):
    job_id: str
    status: str


class BatchSubmittedResponse(BaseModel):
    batch_id: str
    status: str
    total_pages: int
    status_url: str
    result_url: str


class BatchPageStatusResponse(BaseModel):
    filename: str
    status: str
    detected_source_lang: str | None = None
    text_block_count: int | None = None
    error: str | None = None


class BatchStatusResponse(BaseModel):
    batch_id: str
    status: str
    total_pages: int
    completed_pages: int
    failed_pages: int
    fail_fast: bool
    output_format: str
    created_at: str
    updated_at: str
    error: str | None = None
    pages: list[BatchPageStatusResponse]
    result_url: str | None = None


class BatchDeleteResponse(BaseModel):
    batch_id: str
    status: str


class AdminLoginRequest(BaseModel):
    password: str = ""


class AdminTokenVerifyRequest(BaseModel):
    token: str = ""


class WorkflowUpsertRequest(BaseModel):
    workflow_id: str | None = None
    name: str
    description: str = ""
    source_type: str = "local_dir"
    source_config: dict[str, object] = {}
    destination_type: str = "archive"
    destination_config: dict[str, object] = {}
    pipeline_config: dict[str, object] = {}
    trigger_type: str = "manual"
    trigger_config: dict[str, object] = {}
    enabled: bool = True


class TokenCreateRequest(BaseModel):
    name: str = "API Token"


class RuntimeSettingsUpdateRequest(BaseModel):
    default_inpaint_model: str | None = None
    auto_text_color: bool | None = None
    ocr_retry_enabled: bool | None = None
    default_fonts_by_lang: dict[str, str] | None = None

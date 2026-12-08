from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response

from scanflow.api.deps import get_runtime, require_api_token
from scanflow.api.helpers import workflow_dict, workflow_run_dict
from scanflow.api.schemas.common import WorkflowUpsertRequest
from scanflow.jobs import JobQueueFullError

router = APIRouter()


@router.get("/v2/workflows/capabilities", summary="List supported workflow sources and destinations")
def workflow_capabilities(request: Request, _: None = Depends(require_api_token)) -> dict[str, object]:
    return get_runtime(request).workflows.capabilities()


@router.post("/v2/workflows/test-source", summary="Dry-run workflow source discovery")
def test_workflow_source(payload: WorkflowUpsertRequest, request: Request, _: None = Depends(require_api_token)) -> dict[str, object]:
    try:
        return get_runtime(request).workflows.test_source(payload.model_dump())
    except (ValueError, RuntimeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/v2/workflows/{workflow_id}/toggle", summary="Enable or disable a workflow schedule")
def toggle_workflow(workflow_id: str, request: Request, _: None = Depends(require_api_token)) -> dict[str, object]:
    runtime = get_runtime(request)
    existing = runtime.workflows.get_workflow(workflow_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="workflow not found")
    payload = workflow_dict(existing)
    payload["enabled"] = not existing.enabled
    updated = runtime.workflows.upsert_workflow(payload, workflow_id=workflow_id)
    return workflow_dict(updated)


@router.get("/v2/workflows", summary="List saved workflows and recent runs")
def list_workflows(request: Request, _: None = Depends(require_api_token)) -> dict[str, object]:
    runtime = get_runtime(request)
    return {
        "workflows": [workflow_dict(wf) for wf in runtime.workflows.list_workflows()],
        "runs": [workflow_run_dict(run) for run in runtime.workflows.list_runs()],
    }


@router.post("/v2/workflows", status_code=201, summary="Create or update a workflow definition")
def save_workflow(payload: WorkflowUpsertRequest, request: Request, _: None = Depends(require_api_token)) -> dict[str, object]:
    try:
        wf = get_runtime(request).workflows.upsert_workflow(payload.model_dump(), workflow_id=payload.workflow_id)
    except (ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return workflow_dict(wf)


@router.delete("/v2/workflows/{workflow_id}", summary="Delete a saved workflow")
def delete_workflow(workflow_id: str, request: Request, _: None = Depends(require_api_token)) -> dict[str, object]:
    if not get_runtime(request).workflows.delete_workflow(workflow_id):
        raise HTTPException(status_code=404, detail="workflow not found")
    return {"workflow_id": workflow_id, "deleted": True}


@router.post("/v2/workflows/{workflow_id}/run", status_code=202, summary="Run a saved workflow")
def run_workflow(workflow_id: str, request: Request, _: None = Depends(require_api_token)) -> dict[str, object]:
    try:
        run = get_runtime(request).workflows.submit_run(workflow_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="workflow not found") from exc
    except JobQueueFullError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return workflow_run_dict(run)


@router.get("/v2/workflows/runs/{run_id}", summary="Get workflow run status, pages, and logs")
def get_workflow_run(run_id: str, request: Request, _: None = Depends(require_api_token)) -> dict[str, object]:
    run = get_runtime(request).workflows.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="workflow run not found")
    return workflow_run_dict(run)


@router.get("/v2/workflows/runs/{run_id}/result", response_class=Response, summary="Download archive produced by a workflow run")
def get_workflow_run_result(run_id: str, request: Request, _: None = Depends(require_api_token)) -> Response:
    run = get_runtime(request).workflows.get_run(run_id, include_bytes=True)
    if run is None:
        raise HTTPException(status_code=404, detail="workflow run not found")
    if run.status in {"queued", "running", "cancelled"}:
        raise HTTPException(status_code=409, detail=f"workflow run is {run.status}")
    if run.archive_bytes is None:
        raise HTTPException(status_code=404, detail="no downloadable archive for this workflow run")
    ext = run.archive_format or "zip"
    return Response(
        content=run.archive_bytes,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="workflow-{run.run_id[:8]}.{ext}"',
            "X-Completed-Pages": str(run.completed_pages),
            "X-Failed-Pages": str(run.failed_pages),
        },
    )


@router.delete("/v2/workflows/runs/{run_id}", summary="Cancel or remove a workflow run")
def delete_workflow_run(run_id: str, request: Request, _: None = Depends(require_api_token)) -> dict[str, object]:
    run = get_runtime(request).workflows.cancel_or_delete_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="workflow run not found")
    return workflow_run_dict(run)

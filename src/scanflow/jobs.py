"""Single-worker async job queue for v2 Page translation."""

from __future__ import annotations

import queue
import threading
import time
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Literal

from .detection.page_detection import InvalidPageError
from .pipeline.translation_pipeline import (
    TranslationPipeline,
    TranslationPipelineError,
    TranslationRequest,
)

if TYPE_CHECKING:
    from .storage import Storage

JobStatus = Literal["queued", "running", "completed", "failed", "cancelled"]
_FINISHED_STATUSES = frozenset({"completed", "failed", "cancelled"})


class JobQueueFullError(RuntimeError):
    """Raised when the bounded async queue has reached ``max_queued_jobs``."""


@dataclass
class JobRecord:
    """In-memory state and optional PNG result for one async Page job."""

    job_id: str
    status: JobStatus
    stage: str
    created_at: str
    updated_at: str
    created_monotonic: float
    updated_monotonic: float
    error: str | None = None
    error_status_code: int | None = None
    detected_source_lang: str | None = None
    text_block_count: int | None = None
    inpaint_model: str | None = None
    font_family: str | None = None
    png_bytes: bytes | None = None


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class JobManager:
    """Bounded single-worker queue executing one Page translation at a time."""

    def __init__(
        self,
        pipeline: TranslationPipeline,
        *,
        max_queued_jobs: int = 32,
        job_ttl_seconds: float = 3600.0,
        pipeline_lock: threading.Lock | None = None,
        storage: "Storage | None" = None,
    ) -> None:
        self._pipeline = pipeline
        self._max_queued_jobs = max(1, int(max_queued_jobs))
        self._job_ttl_seconds = max(0.0, float(job_ttl_seconds))
        self._pipeline_lock = pipeline_lock or threading.Lock()
        self._storage = storage
        self._lock = threading.Lock()
        self._jobs: dict[str, JobRecord] = {}
        self._queue: queue.Queue[tuple[str, TranslationRequest] | None] = queue.Queue()
        self._worker: threading.Thread | None = None
        self._stopping = False

    def _ensure_worker_locked(self) -> None:
        if self._worker is None or not self._worker.is_alive():
            self._stopping = False
            self._worker = threading.Thread(
                target=self._worker_loop,
                name="scanflow-job-worker",
                daemon=True,
            )
            self._worker.start()

    def _prune_expired_locked(self, now_mono: float) -> None:
        expired = [
            job_id
            for job_id, job in self._jobs.items()
            if job.status in _FINISHED_STATUSES
            and (now_mono - job.updated_monotonic) >= self._job_ttl_seconds
        ]
        for job_id in expired:
            del self._jobs[job_id]

    def _worker_loop(self) -> None:
        while True:
            item = self._queue.get()
            try:
                if item is None:
                    return
                job_id, request = item
                with self._lock:
                    job = self._jobs.get(job_id)
                    if job is None or job.status == "cancelled":
                        continue
                    now_iso = _utc_now_iso()
                    now_mono = time.monotonic()
                    job.status = "running"
                    job.stage = "processing"
                    job.updated_at = now_iso
                    job.updated_monotonic = now_mono

                try:
                    with self._pipeline_lock:
                        result = self._pipeline.translate(request)
                except InvalidPageError as exc:
                    self._finish_failed(job_id, str(exc), 400)
                except TranslationPipelineError as exc:
                    self._finish_failed(job_id, str(exc), exc.status_code)
                except Exception:
                    self._finish_failed(job_id, "Page translation failed", 500)
                else:
                    with self._lock:
                        job = self._jobs.get(job_id)
                        if job is None or job.status == "cancelled":
                            continue
                        job.status = "completed"
                        job.stage = "completed"
                        job.png_bytes = result.png_bytes
                        job.detected_source_lang = result.detected_source_lang
                        job.text_block_count = result.text_block_count
                        job.inpaint_model = result.inpaint_model
                        job.font_family = result.font_family
                        job.updated_at = _utc_now_iso()
                        job.updated_monotonic = time.monotonic()
                        snap = replace(job, png_bytes=None)
                    self._persist_job(snap)
            finally:
                self._queue.task_done()

    def _finish_failed(self, job_id: str, error: str, status_code: int) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.status == "cancelled":
                return
            job.status = "failed"
            job.stage = "failed"
            job.error = error
            job.error_status_code = status_code
            job.png_bytes = None
            job.updated_at = _utc_now_iso()
            job.updated_monotonic = time.monotonic()
            snap = replace(job, png_bytes=None)
        self._persist_job(snap)

    def _persist_job(self, job: JobRecord) -> None:
        if self._storage is None:
            return
        self._storage.upsert_job_history(
            {
                "job_id": job.job_id,
                "status": job.status,
                "stage": job.stage,
                "detected_source_lang": job.detected_source_lang,
                "text_block_count": job.text_block_count,
                "inpaint_model": job.inpaint_model,
                "font_family": job.font_family,
                "error": job.error,
                "created_at": job.created_at,
                "updated_at": job.updated_at,
            }
        )

    def submit(self, request: TranslationRequest) -> JobRecord:
        """Validate queue capacity, enqueue one Page translation job, and return it."""
        now_mono = time.monotonic()
        now_iso = _utc_now_iso()
        with self._lock:
            self._prune_expired_locked(now_mono)
            active = sum(1 for job in self._jobs.values() if job.status in {"queued", "running"})
            if active >= self._max_queued_jobs:
                raise JobQueueFullError("translation job queue is full")

            job_id = uuid.uuid4().hex
            record = JobRecord(
                job_id=job_id,
                status="queued",
                stage="queued",
                created_at=now_iso,
                updated_at=now_iso,
                created_monotonic=now_mono,
                updated_monotonic=now_mono,
            )
            self._jobs[job_id] = record
            self._ensure_worker_locked()
            self._queue.put((job_id, request))
            snap = replace(record)
        self._persist_job(snap)
        return snap

    def get(self, job_id: str) -> JobRecord | None:
        """Return a snapshot of the job if present and unexpired."""
        now_mono = time.monotonic()
        with self._lock:
            self._prune_expired_locked(now_mono)
            job = self._jobs.get(job_id)
            return replace(job) if job is not None else None

    def list_jobs(self) -> list[JobRecord]:
        """Return snapshots of active in-memory jobs plus persisted history."""
        now_mono = time.monotonic()
        with self._lock:
            self._prune_expired_locked(now_mono)
            by_id: dict[str, JobRecord] = {}
            if self._storage is not None:
                for row in self._storage.list_job_history():
                    by_id[row["job_id"]] = JobRecord(
                        job_id=row["job_id"],
                        status=row["status"],
                        stage=row["stage"],
                        created_at=row["created_at"],
                        updated_at=row["updated_at"],
                        created_monotonic=0.0,
                        updated_monotonic=0.0,
                        error=row.get("error"),
                        detected_source_lang=row.get("detected_source_lang"),
                        text_block_count=row.get("text_block_count"),
                        inpaint_model=row.get("inpaint_model"),
                        font_family=row.get("font_family"),
                        png_bytes=None,
                    )
            for job_id, job in self._jobs.items():
                by_id[job_id] = replace(job, png_bytes=None)
            return sorted(by_id.values(), key=lambda item: item.created_at, reverse=True)

    def cancel_or_delete(self, job_id: str) -> JobRecord | None:
        """Cancel a queued/running job or remove a finished job record."""
        now_mono = time.monotonic()
        with self._lock:
            self._prune_expired_locked(now_mono)
            job = self._jobs.get(job_id)
            if job is None:
                if self._storage is not None:
                    self._storage.delete_job_history(job_id)
                return None
            if job.status in _FINISHED_STATUSES:
                snapshot = replace(job)
                del self._jobs[job_id]
                if self._storage is not None:
                    self._storage.delete_job_history(job_id)
                return snapshot
            job.status = "cancelled"
            job.stage = "cancelled"
            job.png_bytes = None
            job.updated_at = _utc_now_iso()
            job.updated_monotonic = now_mono
            snap = replace(job)
        self._persist_job(snap)
        return snap

    def shutdown(self, timeout: float = 2.0) -> None:
        """Stop the background worker thread if it has been started."""
        with self._lock:
            worker = self._worker
            if worker is None or self._stopping:
                return
            self._stopping = True
            self._queue.put(None)
        worker.join(timeout=timeout)

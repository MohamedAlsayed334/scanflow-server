"""Sequential async batch and multi-Page (.zip/.cbz) translation."""

from __future__ import annotations

import json
import queue
import re
import threading
import time
import uuid
import zipfile
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from io import BytesIO
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Literal

from .detection.page_detection import InvalidPageError
from .jobs import JobQueueFullError
from .pipeline.translation_pipeline import (
    TranslationPipeline,
    TranslationPipelineError,
    TranslationRequest,
)

if TYPE_CHECKING:
    from .storage import Storage

BatchStatus = Literal[
    "queued",
    "running",
    "completed",
    "partial_failure",
    "failed",
    "cancelled",
]
PageStatus = Literal["pending", "running", "completed", "failed", "skipped"]
OutputFormat = Literal["zip", "cbz"]

_FINISHED_BATCH_STATUSES = frozenset({"completed", "partial_failure", "failed", "cancelled"})
_IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp"})


@dataclass(frozen=True)
class BatchPageInput:
    """One validated Page queued as part of a multi-Page batch."""

    filename: str
    page_bytes: bytes


@dataclass
class BatchPageStatus:
    """Observable translation state of one Page inside a batch."""

    filename: str
    status: PageStatus = "pending"
    detected_source_lang: str | None = None
    text_block_count: int | None = None
    error: str | None = None
    error_status_code: int | None = None


@dataclass
class BatchRecord:
    """In-memory state and optional output archive for one batch."""

    batch_id: str
    status: BatchStatus
    total_pages: int
    completed_pages: int
    failed_pages: int
    fail_fast: bool
    output_format: OutputFormat
    pages: list[BatchPageStatus]
    created_at: str
    updated_at: str
    created_monotonic: float
    updated_monotonic: float
    error: str | None = None
    error_status_code: int | None = None
    archive_bytes: bytes | None = None


@dataclass(frozen=True)
class _BatchWorkItem:
    batch_id: str
    pages: tuple[BatchPageInput, ...]
    target_lang: str
    source_lang: str | None
    extra_context: str | None
    fail_fast: bool
    output_format: OutputFormat
    ocr_retry: bool | None = None
    allow_v2_languages: bool = True
    glossary: dict[str, str] | None = None
    inpaint_model: str | None = None
    font_family: str | None = None


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _natural_sort_key(name: str) -> list[int | str]:
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", name)]


def _sanitize_page_filename(raw_name: str, index: int) -> str:
    parts = [
        part for part in PurePosixPath(raw_name.replace("\\", "/")).parts if part not in {"", "."}
    ]
    base = parts[-1] if parts else f"page_{index + 1:03d}.png"
    if base in {"..", "."}:
        base = f"page_{index + 1:03d}.png"
    return base


def _output_png_name(filename: str, index: int, used: set[str]) -> str:
    stem = PurePosixPath(filename).stem or f"page_{index + 1:03d}"
    candidate = f"{stem}.png"
    suffix = 2
    while candidate in used:
        candidate = f"{stem}_{suffix}.png"
        suffix += 1
    used.add(candidate)
    return candidate


def extract_pages_from_archive(
    archive_bytes: bytes,
    *,
    max_pages: int,
    max_page_bytes: int,
    validate_page_fn,
) -> list[BatchPageInput]:
    """Extract and validate Pages from a ``.zip`` or ``.cbz`` archive."""
    if not archive_bytes:
        raise ValueError("archive upload is empty")

    try:
        zf = zipfile.ZipFile(BytesIO(archive_bytes))
    except (zipfile.BadZipFile, OSError) as exc:
        raise ValueError("invalid zip/cbz archive") from exc

    pages: list[BatchPageInput] = []
    with zf:
        entries = [
            info
            for info in zf.infolist()
            if not info.is_dir()
            and not info.filename.startswith("__MACOSX/")
            and not PurePosixPath(info.filename.replace("\\", "/")).name.startswith(".")
        ]
        entries.sort(key=lambda info: _natural_sort_key(info.filename))

        for info in entries:
            posix = PurePosixPath(info.filename.replace("\\", "/"))
            if ".." in posix.parts:
                raise ValueError("archive contains unsafe path traversal")
            if posix.suffix.lower() not in _IMAGE_EXTENSIONS:
                continue
            if info.file_size > max_page_bytes:
                raise ValueError(f"Page {posix.name!r} exceeds upload limit")
            if len(pages) >= max_pages:
                raise ValueError(f"batch exceeds maximum of {max_pages} Pages")

            data = zf.read(info)
            if not validate_page_fn(data, max_page_bytes):
                raise ValueError(f"Page {posix.name!r} is invalid or unsupported")
            pages.append(
                BatchPageInput(
                    filename=_sanitize_page_filename(info.filename, len(pages)),
                    page_bytes=data,
                )
            )

    if not pages:
        raise ValueError("archive contains no valid PNG, JPEG, or WebP Pages")
    return pages


def _build_archive(
    rendered_pages: list[tuple[str, bytes]],
    page_statuses: list[BatchPageStatus],
) -> bytes:
    buffer = BytesIO()
    manifest = {
        "total_pages": len(page_statuses),
        "completed_pages": sum(1 for p in page_statuses if p.status == "completed"),
        "failed_pages": sum(1 for p in page_statuses if p.status == "failed"),
        "pages": [
            {
                "filename": p.filename,
                "status": p.status,
                "detected_source_lang": p.detected_source_lang,
                "text_block_count": p.text_block_count,
                "error": p.error,
            }
            for p in page_statuses
        ],
    }
    with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arcname, png_bytes in rendered_pages:
            zf.writestr(arcname, png_bytes)
        zf.writestr("manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False))
    return buffer.getvalue()


class BatchManager:
    """Bounded single-worker manager translating multi-Page batches sequentially."""

    def __init__(
        self,
        pipeline: TranslationPipeline,
        *,
        max_queued_batches: int = 32,
        batch_ttl_seconds: float = 3600.0,
        pipeline_lock: threading.Lock | None = None,
        storage: "Storage | None" = None,
    ) -> None:
        self._pipeline = pipeline
        self._max_queued_batches = max(1, int(max_queued_batches))
        self._batch_ttl_seconds = max(0.0, float(batch_ttl_seconds))
        self._pipeline_lock = pipeline_lock
        self._storage = storage
        self._lock = threading.Lock()
        self._batches: dict[str, BatchRecord] = {}
        self._queue: queue.Queue[_BatchWorkItem | None] = queue.Queue()
        self._worker: threading.Thread | None = None
        self._stopping = False

    def _ensure_worker_locked(self) -> None:
        if self._worker is None or not self._worker.is_alive():
            self._stopping = False
            self._worker = threading.Thread(
                target=self._worker_loop,
                name="scanflow-batch-worker",
                daemon=True,
            )
            self._worker.start()

    def _prune_expired_locked(self, now_mono: float) -> None:
        expired = [
            batch_id
            for batch_id, batch in self._batches.items()
            if batch.status in _FINISHED_BATCH_STATUSES
            and (now_mono - batch.updated_monotonic) >= self._batch_ttl_seconds
        ]
        for batch_id in expired:
            del self._batches[batch_id]

    @staticmethod
    def _snapshot(record: BatchRecord) -> BatchRecord:
        return replace(record, pages=[replace(p) for p in record.pages])

    def _is_cancelled(self, batch_id: str) -> bool:
        with self._lock:
            batch = self._batches.get(batch_id)
            return batch is None or batch.status == "cancelled"

    def _worker_loop(self) -> None:
        while True:
            item = self._queue.get()
            try:
                if item is None:
                    return
                self._process_batch(item)
            finally:
                self._queue.task_done()

    def _process_batch(self, item: _BatchWorkItem) -> None:
        with self._lock:
            batch = self._batches.get(item.batch_id)
            if batch is None or batch.status == "cancelled":
                return
            batch.status = "running"
            batch.updated_at = _utc_now_iso()
            batch.updated_monotonic = time.monotonic()
            snap = self._snapshot(batch)
        self._persist_batch(snap)

        rendered: list[tuple[str, bytes]] = []
        used_names: set[str] = set()
        last_error: str | None = None
        last_error_code: int | None = None

        for idx, page in enumerate(item.pages):
            if self._is_cancelled(item.batch_id):
                return

            with self._lock:
                batch = self._batches.get(item.batch_id)
                if batch is None or batch.status == "cancelled":
                    return
                batch.pages[idx].status = "running"
                batch.updated_at = _utc_now_iso()
                batch.updated_monotonic = time.monotonic()

            lock_ctx = self._pipeline_lock if self._pipeline_lock is not None else nullcontext()
            try:
                with lock_ctx:
                    result = self._pipeline.translate(
                        TranslationRequest(
                            page_bytes=page.page_bytes,
                            target_lang=item.target_lang,
                            source_lang=item.source_lang,
                            extra_context=item.extra_context,
                            ocr_retry=item.ocr_retry,
                            allow_v2_languages=item.allow_v2_languages,
                            glossary=item.glossary,
                            inpaint_model=item.inpaint_model,
                            font_family=item.font_family,
                        )
                    )
            except InvalidPageError as exc:
                err_msg, err_code = str(exc), 400
            except TranslationPipelineError as exc:
                err_msg, err_code = str(exc), exc.status_code
            except Exception:
                err_msg, err_code = "Page translation failed", 500
            else:
                out_name = _output_png_name(page.filename, idx, used_names)
                rendered.append((out_name, result.png_bytes))
                with self._lock:
                    batch = self._batches.get(item.batch_id)
                    if batch is None or batch.status == "cancelled":
                        return
                    page_status = batch.pages[idx]
                    page_status.status = "completed"
                    page_status.detected_source_lang = result.detected_source_lang
                    page_status.text_block_count = result.text_block_count
                    batch.completed_pages += 1
                    batch.updated_at = _utc_now_iso()
                    batch.updated_monotonic = time.monotonic()
                continue

            last_error = err_msg
            last_error_code = err_code
            fail_fast_snap: BatchRecord | None = None
            with self._lock:
                batch = self._batches.get(item.batch_id)
                if batch is None or batch.status == "cancelled":
                    return
                page_status = batch.pages[idx]
                page_status.status = "failed"
                page_status.error = err_msg
                page_status.error_status_code = err_code
                batch.failed_pages += 1
                if item.fail_fast:
                    for rem in batch.pages[idx + 1 :]:
                        rem.status = "skipped"
                    batch.status = "failed"
                    batch.error = err_msg
                    batch.error_status_code = err_code
                    batch.archive_bytes = None
                    batch.updated_at = _utc_now_iso()
                    batch.updated_monotonic = time.monotonic()
                    fail_fast_snap = self._snapshot(batch)
                else:
                    batch.updated_at = _utc_now_iso()
                    batch.updated_monotonic = time.monotonic()
            if fail_fast_snap is not None:
                self._persist_batch(fail_fast_snap)
                return

        with self._lock:
            batch = self._batches.get(item.batch_id)
            if batch is None or batch.status == "cancelled":
                return
            if batch.completed_pages == 0:
                batch.status = "failed"
                batch.error = last_error or "all Pages in batch failed"
                batch.error_status_code = last_error_code or 500
                batch.archive_bytes = None
            else:
                batch.archive_bytes = _build_archive(rendered, batch.pages)
                batch.status = "partial_failure" if batch.failed_pages > 0 else "completed"
                if batch.failed_pages > 0:
                    batch.error = f"{batch.failed_pages} of {batch.total_pages} Pages failed"
            batch.updated_at = _utc_now_iso()
            batch.updated_monotonic = time.monotonic()
            snap = self._snapshot(batch)
        self._persist_batch(snap)

    def _persist_batch(self, batch: BatchRecord) -> None:
        if self._storage is None:
            return
        self._storage.upsert_batch_history(
            {
                "batch_id": batch.batch_id,
                "status": batch.status,
                "total_pages": batch.total_pages,
                "completed_pages": batch.completed_pages,
                "failed_pages": batch.failed_pages,
                "fail_fast": batch.fail_fast,
                "output_format": batch.output_format,
                "error": batch.error,
                "pages": [
                    {
                        "filename": p.filename,
                        "status": p.status,
                        "detected_source_lang": p.detected_source_lang,
                        "text_block_count": p.text_block_count,
                        "error": p.error,
                    }
                    for p in batch.pages
                ],
                "created_at": batch.created_at,
                "updated_at": batch.updated_at,
            }
        )

    def submit(
        self,
        pages: list[BatchPageInput],
        *,
        target_lang: str,
        source_lang: str | None = None,
        extra_context: str | None = None,
        fail_fast: bool = False,
        output_format: OutputFormat = "zip",
        ocr_retry: bool | None = None,
        allow_v2_languages: bool = True,
        glossary: dict[str, str] | None = None,
        inpaint_model: str | None = None,
        font_family: str | None = None,
    ) -> BatchRecord:
        """Enqueue a multi-Page batch for strictly sequential processing."""
        if not pages:
            raise ValueError("batch must contain at least one Page")

        now_mono = time.monotonic()
        now_iso = _utc_now_iso()
        with self._lock:
            self._prune_expired_locked(now_mono)
            active = sum(1 for b in self._batches.values() if b.status in {"queued", "running"})
            if active >= self._max_queued_batches:
                raise JobQueueFullError("translation batch queue is full")

            batch_id = uuid.uuid4().hex
            record = BatchRecord(
                batch_id=batch_id,
                status="queued",
                total_pages=len(pages),
                completed_pages=0,
                failed_pages=0,
                fail_fast=fail_fast,
                output_format=output_format,
                pages=[BatchPageStatus(filename=p.filename) for p in pages],
                created_at=now_iso,
                updated_at=now_iso,
                created_monotonic=now_mono,
                updated_monotonic=now_mono,
            )
            self._batches[batch_id] = record
            self._ensure_worker_locked()
            self._queue.put(
                _BatchWorkItem(
                    batch_id=batch_id,
                    pages=tuple(pages),
                    target_lang=target_lang,
                    source_lang=source_lang,
                    extra_context=extra_context,
                    fail_fast=fail_fast,
                    output_format=output_format,
                    ocr_retry=ocr_retry,
                    allow_v2_languages=allow_v2_languages,
                    glossary=glossary,
                    inpaint_model=inpaint_model,
                    font_family=font_family,
                )
            )
            snap = self._snapshot(record)
        self._persist_batch(snap)
        return snap

    def get(self, batch_id: str) -> BatchRecord | None:
        """Return a snapshot of the batch if present and unexpired."""
        now_mono = time.monotonic()
        with self._lock:
            self._prune_expired_locked(now_mono)
            batch = self._batches.get(batch_id)
            return self._snapshot(batch) if batch is not None else None

    def list_batches(self) -> list[BatchRecord]:
        """Return snapshots of active batches plus persisted batch history."""
        now_mono = time.monotonic()
        with self._lock:
            self._prune_expired_locked(now_mono)
            by_id: dict[str, BatchRecord] = {}
            if self._storage is not None:
                for row in self._storage.list_batch_history():
                    by_id[row["batch_id"]] = BatchRecord(
                        batch_id=row["batch_id"],
                        status=row["status"],
                        total_pages=row["total_pages"],
                        completed_pages=row["completed_pages"],
                        failed_pages=row["failed_pages"],
                        fail_fast=row["fail_fast"],
                        output_format=row["output_format"],
                        created_at=row["created_at"],
                        updated_at=row["updated_at"],
                        created_monotonic=0.0,
                        updated_monotonic=0.0,
                        error=row.get("error"),
                        pages=[BatchPageStatus(**p) for p in row.get("pages", [])],
                        archive_bytes=None,
                    )
            for batch_id, batch in self._batches.items():
                by_id[batch_id] = replace(
                    batch, pages=[replace(p) for p in batch.pages], archive_bytes=None
                )
            return sorted(by_id.values(), key=lambda item: item.created_at, reverse=True)

    def cancel_or_delete(self, batch_id: str) -> BatchRecord | None:
        """Cancel a queued/running batch or delete a finished batch record."""
        now_mono = time.monotonic()
        with self._lock:
            self._prune_expired_locked(now_mono)
            batch = self._batches.get(batch_id)
            if batch is None:
                if self._storage is not None:
                    self._storage.delete_batch_history(batch_id)
                return None
            if batch.status in _FINISHED_BATCH_STATUSES:
                snapshot = self._snapshot(batch)
                del self._batches[batch_id]
                if self._storage is not None:
                    self._storage.delete_batch_history(batch_id)
                return snapshot
            batch.status = "cancelled"
            batch.archive_bytes = None
            batch.updated_at = _utc_now_iso()
            batch.updated_monotonic = now_mono
            snap = self._snapshot(batch)
        self._persist_batch(snap)
        return snap

    def shutdown(self, timeout: float = 2.0) -> None:
        """Stop the batch worker thread if started."""
        with self._lock:
            worker = self._worker
            if worker is None or self._stopping:
                return
            self._stopping = True
            self._queue.put(None)
        worker.join(timeout=timeout)

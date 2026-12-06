"""Extensible script/workflow automation engine with pluggable sources and destinations."""

from __future__ import annotations

import json
import os
import queue
import re
import shlex
import subprocess
import threading
import time
import uuid
import zipfile
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any, Callable, Literal
from urllib.parse import urlparse

import httpx

from .batches import _natural_sort_key
from .detection.page_detection import InvalidPageError
from .inpainting import SUPPORTED_INPAINT_MODELS
from .jobs import JobQueueFullError
from .languages import V2_SUPPORTED_SOURCE_LANGS, V2_SUPPORTED_TARGET_LANGS
from .pipeline.translation_pipeline import (
    TranslationPipeline,
    TranslationPipelineError,
    TranslationRequest,
)

SourceType = Literal["local_dir", "url_list", "command"]
DestinationType = Literal["archive", "local_dir", "webhook"]
RunStatus = Literal["queued", "running", "completed", "partial_failure", "failed", "cancelled"]
PageStatus = Literal["pending", "running", "completed", "failed", "skipped"]

_FINISHED_STATUSES = frozenset({"completed", "partial_failure", "failed", "cancelled"})
_IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")

SOURCE_CAPABILITIES: list[dict[str, Any]] = [
    {
        "type": "local_dir",
        "label": "Local folder (under WORKFLOW_DATA_DIR)",
        "description": "Scan a folder inside WORKFLOW_DATA_DIR for PNG/JPEG/WebP pages in natural order.",
        "fields": ["path"],
    },
    {
        "type": "url_list",
        "label": "Image URL list",
        "description": "Fetch a list of HTTP/HTTPS page image URLs sequentially.",
        "fields": ["urls"],
    },
    {
        "type": "command",
        "label": "Custom script / command hook",
        "description": (
            "Run a script that outputs local paths (under WORKFLOW_DATA_DIR) or image URLs "
            "(requires WORKFLOW_ALLOW_COMMANDS=true)."
        ),
        "fields": ["command", "timeout_seconds"],
    },
]

DESTINATION_CAPABILITIES: list[dict[str, Any]] = [
    {
        "type": "archive",
        "label": "Downloadable .zip / .cbz archive",
        "description": "Bundle translated PNGs and manifest.json for download from the Workflows page.",
        "fields": ["format"],
    },
    {
        "type": "local_dir",
        "label": "Local output folder (under WORKFLOW_DATA_DIR)",
        "description": "Write each translated PNG and manifest.json directly to a folder on disk.",
        "fields": ["path"],
    },
    {
        "type": "webhook",
        "label": "Webhook / HTTP upload",
        "description": "POST each translated PNG + metadata headers to an external HTTP(S) endpoint.",
        "fields": ["url", "headers"],
    },
]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sanitize_filename(name: str, fallback: str) -> str:
    stem = Path(name).stem or fallback
    safe_stem = _SAFE_NAME_RE.sub("_", stem).strip("._") or fallback
    return f"{safe_stem}.png"


def resolve_safe_workflow_path(raw_path: str, base_dir: Path, *, create: bool = False) -> Path:
    """Resolve ``raw_path`` inside ``base_dir`` without allowing directory escape."""
    cleaned = (raw_path or "").strip()
    if not cleaned:
        raise ValueError("path must not be empty")
    base_resolved = base_dir.resolve()
    candidate = Path(cleaned)
    resolved = (
        candidate.resolve()
        if candidate.is_absolute()
        else (base_resolved / candidate).resolve()
    )
    if resolved != base_resolved and base_resolved not in resolved.parents:
        raise ValueError(f"path must stay within WORKFLOW_DATA_DIR ({base_dir})")
    if create:
        resolved.mkdir(parents=True, exist_ok=True)
    return resolved


@dataclass
class WorkflowDefinition:
    """Saved automated translation workflow definition."""

    workflow_id: str
    name: str
    description: str = ""
    source_type: SourceType = "local_dir"
    source_config: dict[str, Any] = field(default_factory=dict)
    destination_type: DestinationType = "archive"
    destination_config: dict[str, Any] = field(default_factory=dict)
    pipeline_config: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=_utc_now_iso)
    updated_at: str = field(default_factory=_utc_now_iso)


@dataclass
class WorkflowRunPage:
    """Per-page status and delivery metadata within one workflow run."""

    filename: str
    source: str
    status: PageStatus = "pending"
    detected_source_lang: str | None = None
    text_block_count: int | None = None
    destination_ref: str | None = None
    error: str | None = None


@dataclass
class WorkflowRunRecord:
    """Execution state, live logs, and optional archive result of a workflow run."""

    run_id: str
    workflow_id: str
    workflow_name: str
    status: RunStatus
    total_pages: int
    completed_pages: int
    failed_pages: int
    destination_type: DestinationType
    created_at: str
    updated_at: str
    created_monotonic: float
    updated_monotonic: float
    error: str | None = None
    logs: list[str] = field(default_factory=list)
    pages: list[WorkflowRunPage] = field(default_factory=list)
    archive_format: str = "zip"
    archive_bytes: bytes | None = None


def validate_workflow_payload(
    payload: dict[str, Any],
    *,
    data_dir: Path,
    allow_commands: bool,
) -> dict[str, Any]:
    """Validate and normalize a workflow definition payload."""
    name = str(payload.get("name") or "").strip()
    if not name:
        raise ValueError("workflow name is required")

    source_type = str(payload.get("source_type") or "").strip()
    if source_type not in {"local_dir", "url_list", "command"}:
        raise ValueError(f"unsupported source_type: {source_type!r}")
    if source_type == "command" and not allow_commands:
        raise ValueError("command source hooks require WORKFLOW_ALLOW_COMMANDS=true")

    source_config = dict(payload.get("source_config") or {})
    if source_type == "local_dir":
        resolve_safe_workflow_path(str(source_config.get("path") or ""), data_dir, create=False)
    elif source_type == "url_list":
        raw_urls = source_config.get("urls")
        urls = (
            [line.strip() for line in raw_urls.splitlines() if line.strip()]
            if isinstance(raw_urls, str)
            else [str(u).strip() for u in (raw_urls or []) if str(u).strip()]
        )
        if not urls:
            raise ValueError("url_list source requires at least one http(s) URL")
        for url in urls:
            parsed = urlparse(url)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise ValueError(f"invalid image URL: {url!r}")
        source_config["urls"] = urls
    elif source_type == "command":
        cmd = str(source_config.get("command") or "").strip()
        if not cmd:
            raise ValueError("command source requires a non-empty command")
        source_config["command"] = cmd
        source_config["timeout_seconds"] = max(
            1.0, min(300.0, float(source_config.get("timeout_seconds") or 30.0))
        )

    destination_type = str(payload.get("destination_type") or "archive").strip()
    if destination_type not in {"archive", "local_dir", "webhook"}:
        raise ValueError(f"unsupported destination_type: {destination_type!r}")
    destination_config = dict(payload.get("destination_config") or {})
    if destination_type == "archive":
        fmt = str(destination_config.get("format") or "zip").strip().lower()
        if fmt not in {"zip", "cbz"}:
            raise ValueError("archive destination format must be 'zip' or 'cbz'")
        destination_config["format"] = fmt
    elif destination_type == "local_dir":
        resolve_safe_workflow_path(
            str(destination_config.get("path") or ""), data_dir, create=False
        )
    elif destination_type == "webhook":
        url = str(destination_config.get("url") or "").strip()
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("webhook destination requires a valid http(s) URL")
        destination_config["url"] = url

    pipe = dict(payload.get("pipeline_config") or {})
    target_lang = str(pipe.get("target_lang") or "ar").strip()
    if target_lang not in V2_SUPPORTED_TARGET_LANGS:
        raise ValueError(f"unsupported target_lang: {target_lang!r}")
    source_lang = pipe.get("source_lang")
    source_lang = str(source_lang).strip() if source_lang else None
    if source_lang is not None and source_lang not in V2_SUPPORTED_SOURCE_LANGS:
        raise ValueError(f"unsupported source_lang: {source_lang!r}")
    inpaint_model = pipe.get("inpaint_model")
    inpaint_model = str(inpaint_model).strip().lower() if inpaint_model else None
    if inpaint_model is not None and inpaint_model not in SUPPORTED_INPAINT_MODELS:
        raise ValueError(f"unsupported inpaint_model: {inpaint_model!r}")

    glossary = pipe.get("glossary")
    if isinstance(glossary, str):
        glossary = json.loads(glossary) if glossary.strip() else None
    if glossary is not None and (
        not isinstance(glossary, dict)
        or not all(isinstance(k, str) and isinstance(v, str) for k, v in glossary.items())
    ):
        raise ValueError("glossary must be an object mapping strings to strings")

    normalized_pipe = {
        "target_lang": target_lang,
        "source_lang": source_lang,
        "inpaint_model": inpaint_model,
        "font_family": str(pipe.get("font_family") or "").strip() or None,
        "ocr_retry": pipe.get("ocr_retry"),
        "extra_context": str(pipe.get("extra_context") or "").strip() or None,
        "glossary": glossary,
        "fail_fast": bool(pipe.get("fail_fast", False)),
    }

    return {
        "name": name,
        "description": str(payload.get("description") or "").strip(),
        "source_type": source_type,
        "source_config": source_config,
        "destination_type": destination_type,
        "destination_config": destination_config,
        "pipeline_config": normalized_pipe,
    }


class WorkflowManager:
    """Manages saved workflow definitions and sequential background workflow runs."""

    def __init__(
        self,
        pipeline: TranslationPipeline,
        *,
        data_dir: Path,
        max_upload_bytes: int,
        max_batch_pages: int = 50,
        allow_commands: bool = False,
        max_queued_runs: int = 32,
        run_ttl_seconds: float = 3600.0,
        pipeline_lock: threading.Lock | None = None,
        validate_page_fn: Callable[[bytes, int], bool] | None = None,
        http_client_factory: Callable[[], httpx.Client] | None = None,
    ) -> None:
        self._pipeline = pipeline
        self._data_dir = Path(data_dir)
        self._max_upload_bytes = int(max_upload_bytes)
        self._max_batch_pages = max(1, int(max_batch_pages))
        self._allow_commands = bool(allow_commands)
        self._max_queued_runs = max(1, int(max_queued_runs))
        self._run_ttl_seconds = max(0.0, float(run_ttl_seconds))
        self._pipeline_lock = pipeline_lock or threading.Lock()
        self._validate_page_fn = validate_page_fn
        self._http_client_factory = http_client_factory or (
            lambda: httpx.Client(timeout=30.0, follow_redirects=True)
        )

        self._lock = threading.Lock()
        self._workflows: dict[str, WorkflowDefinition] = {}
        self._runs: dict[str, WorkflowRunRecord] = {}
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._worker: threading.Thread | None = None
        self._stopping = False
        self._store_path = self._data_dir / "workflows.json"
        self._load_definitions()

    def _load_definitions(self) -> None:
        if not self._store_path.is_file():
            return
        try:
            raw = json.loads(self._store_path.read_text(encoding="utf-8"))
        except Exception:
            return
        for item in raw if isinstance(raw, list) else []:
            try:
                wf = WorkflowDefinition(**item)
                self._workflows[wf.workflow_id] = wf
            except TypeError:
                continue

    def _save_definitions_locked(self) -> None:
        self._data_dir.mkdir(parents=True, exist_ok=True)
        payload = [asdict(wf) for wf in self._workflows.values()]
        self._store_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    def capabilities(self) -> dict[str, Any]:
        return {
            "data_dir": str(self._data_dir),
            "allow_commands": self._allow_commands,
            "sources": SOURCE_CAPABILITIES,
            "destinations": DESTINATION_CAPABILITIES,
        }

    def list_workflows(self) -> list[WorkflowDefinition]:
        with self._lock:
            return [replace(wf) for wf in self._workflows.values()]

    def get_workflow(self, workflow_id: str) -> WorkflowDefinition | None:
        with self._lock:
            wf = self._workflows.get(workflow_id)
            return replace(wf) if wf is not None else None

    def upsert_workflow(
        self, payload: dict[str, Any], *, workflow_id: str | None = None
    ) -> WorkflowDefinition:
        normalized = validate_workflow_payload(
            payload, data_dir=self._data_dir, allow_commands=self._allow_commands
        )
        now = _utc_now_iso()
        with self._lock:
            wf_id = (workflow_id or str(payload.get("workflow_id") or "")).strip() or uuid.uuid4().hex[:12]
            existing = self._workflows.get(wf_id)
            wf = WorkflowDefinition(
                workflow_id=wf_id,
                created_at=existing.created_at if existing else now,
                updated_at=now,
                **normalized,
            )
            self._workflows[wf_id] = wf
            self._save_definitions_locked()
            return replace(wf)

    def delete_workflow(self, workflow_id: str) -> bool:
        with self._lock:
            if workflow_id not in self._workflows:
                return False
            del self._workflows[workflow_id]
            self._save_definitions_locked()
            return True

    def _ensure_worker_locked(self) -> None:
        if self._worker is None or not self._worker.is_alive():
            self._stopping = False
            self._worker = threading.Thread(
                target=self._worker_loop,
                name="scanflow-workflow-worker",
                daemon=True,
            )
            self._worker.start()

    def _prune_expired_runs_locked(self, now_mono: float) -> None:
        expired = [
            run_id
            for run_id, run in self._runs.items()
            if run.status in _FINISHED_STATUSES
            and (now_mono - run.updated_monotonic) >= self._run_ttl_seconds
        ]
        for run_id in expired:
            del self._runs[run_id]

    def submit_run(self, workflow_id: str) -> WorkflowRunRecord:
        now_mono = time.monotonic()
        now_iso = _utc_now_iso()
        with self._lock:
            self._prune_expired_runs_locked(now_mono)
            wf = self._workflows.get(workflow_id)
            if wf is None:
                raise KeyError(workflow_id)
            active = sum(1 for run in self._runs.values() if run.status in {"queued", "running"})
            if active >= self._max_queued_runs:
                raise JobQueueFullError("workflow run queue is full")
            run_id = uuid.uuid4().hex
            fmt = str(wf.destination_config.get("format") or "zip")
            record = WorkflowRunRecord(
                run_id=run_id,
                workflow_id=wf.workflow_id,
                workflow_name=wf.name,
                status="queued",
                total_pages=0,
                completed_pages=0,
                failed_pages=0,
                destination_type=wf.destination_type,
                created_at=now_iso,
                updated_at=now_iso,
                created_monotonic=now_mono,
                updated_monotonic=now_mono,
                archive_format=fmt if fmt in {"zip", "cbz"} else "zip",
                logs=[f"[{now_iso}] Queued workflow '{wf.name}' ({wf.source_type} -> {wf.destination_type})"],
            )
            self._runs[run_id] = record
            self._ensure_worker_locked()
            self._queue.put(run_id)
            return self._snapshot_run(record, include_bytes=False)

    def list_runs(self) -> list[WorkflowRunRecord]:
        now_mono = time.monotonic()
        with self._lock:
            self._prune_expired_runs_locked(now_mono)
            runs = sorted(self._runs.values(), key=lambda r: r.created_monotonic, reverse=True)
            return [self._snapshot_run(r, include_bytes=False) for r in runs]

    def get_run(self, run_id: str, *, include_bytes: bool = False) -> WorkflowRunRecord | None:
        now_mono = time.monotonic()
        with self._lock:
            self._prune_expired_runs_locked(now_mono)
            run = self._runs.get(run_id)
            return self._snapshot_run(run, include_bytes=include_bytes) if run is not None else None

    def cancel_or_delete_run(self, run_id: str) -> WorkflowRunRecord | None:
        now_mono = time.monotonic()
        with self._lock:
            self._prune_expired_runs_locked(now_mono)
            run = self._runs.get(run_id)
            if run is None:
                return None
            if run.status in _FINISHED_STATUSES:
                snap = self._snapshot_run(run, include_bytes=False)
                del self._runs[run_id]
                return snap
            run.status = "cancelled"
            run.archive_bytes = None
            run.updated_at = _utc_now_iso()
            run.updated_monotonic = now_mono
            run.logs.append(f"[{run.updated_at}] Run cancelled by user")
            return self._snapshot_run(run, include_bytes=False)

    @staticmethod
    def _snapshot_run(run: WorkflowRunRecord, *, include_bytes: bool) -> WorkflowRunRecord:
        return replace(
            run,
            logs=list(run.logs),
            pages=[replace(p) for p in run.pages],
            archive_bytes=run.archive_bytes if include_bytes else None,
        )

    def _log(self, run_id: str, message: str) -> None:
        now = _utc_now_iso()
        with self._lock:
            run = self._runs.get(run_id)
            if run is not None:
                run.logs.append(f"[{now}] {message}")
                run.updated_at = now
                run.updated_monotonic = time.monotonic()

    def _collect_inputs(self, wf: WorkflowDefinition) -> list[tuple[str, str]]:
        """Return ``(kind, value)`` pairs where kind is ``'file'`` or ``'url'``."""
        items: list[tuple[str, str]] = []
        if wf.source_type == "local_dir":
            folder = resolve_safe_workflow_path(
                str(wf.source_config.get("path") or ""), self._data_dir, create=False
            )
            if not folder.is_dir():
                raise ValueError(f"source directory does not exist: {folder}")
            files = sorted(
                (p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in _IMAGE_EXTENSIONS),
                key=lambda p: _natural_sort_key(p.name),
            )
            items = [("file", str(p)) for p in files]
        elif wf.source_type == "url_list":
            items = [("url", str(u)) for u in (wf.source_config.get("urls") or [])]
        elif wf.source_type == "command":
            if not self._allow_commands:
                raise ValueError("command source hooks are disabled (WORKFLOW_ALLOW_COMMANDS=false)")
            cmd_str = str(wf.source_config.get("command") or "").strip()
            timeout = float(wf.source_config.get("timeout_seconds") or 30.0)
            self._data_dir.mkdir(parents=True, exist_ok=True)
            proc = subprocess.run(
                shlex.split(cmd_str),
                cwd=str(self._data_dir),
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            if proc.returncode != 0:
                stderr = (proc.stderr or "").strip()[:300]
                raise RuntimeError(f"source command exited {proc.returncode}: {stderr}")
            for raw_line in (proc.stdout or "").splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                if line.startswith(("http://", "https://")):
                    items.append(("url", line))
                else:
                    safe_path = resolve_safe_workflow_path(line, self._data_dir, create=False)
                    items.append(("file", str(safe_path)))

        if not items:
            raise ValueError("workflow source produced 0 input pages")
        if len(items) > self._max_batch_pages:
            raise ValueError(f"workflow source returned {len(items)} pages (limit {self._max_batch_pages})")
        return items

    def _fetch_page_bytes(self, kind: str, value: str) -> tuple[str, bytes]:
        if kind == "file":
            path = Path(value)
            if not path.is_file():
                raise ValueError(f"input file missing: {path.name}")
            if path.stat().st_size > self._max_upload_bytes:
                raise ValueError(f"input file exceeds upload limit: {path.name}")
            data = path.read_bytes()
            name = path.name
        else:
            parsed = urlparse(value)
            with self._http_client_factory() as client:
                resp = client.get(value)
                resp.raise_for_status()
                data = resp.content
            if len(data) > self._max_upload_bytes:
                raise ValueError(f"fetched image exceeds upload limit: {value}")
            name = Path(parsed.path).name or "page.png"

        if self._validate_page_fn is not None and not self._validate_page_fn(
            data, self._max_upload_bytes
        ):
            raise ValueError(f"invalid image upload: {name}")
        return name, data

    def _deliver_page(
        self,
        wf: WorkflowDefinition,
        run_id: str,
        out_name: str,
        png_bytes: bytes,
        meta: dict[str, Any],
        archive_entries: list[tuple[str, bytes]],
    ) -> str:
        if wf.destination_type == "archive":
            archive_entries.append((out_name, png_bytes))
            return f"archive:{out_name}"
        if wf.destination_type == "local_dir":
            out_dir = resolve_safe_workflow_path(
                str(wf.destination_config.get("path") or ""), self._data_dir, create=True
            )
            target = out_dir / out_name
            target.write_bytes(png_bytes)
            return str(target)
        if wf.destination_type == "webhook":
            url = str(wf.destination_config.get("url") or "")
            extra_headers = {
                str(k): str(v)
                for k, v in (wf.destination_config.get("headers") or {}).items()
            }
            headers = {
                **extra_headers,
                "X-Workflow-Id": wf.workflow_id,
                "X-Run-Id": run_id,
                "X-Source-Name": out_name,
                "X-Detected-Source-Lang": str(meta.get("detected_source_lang") or ""),
                "X-Text-Block-Count": str(meta.get("text_block_count") or 0),
            }
            with self._http_client_factory() as client:
                resp = client.post(
                    url,
                    files={"file": (out_name, png_bytes, "image/png")},
                    headers=headers,
                )
                resp.raise_for_status()
            return f"webhook:{resp.status_code}"
        raise ValueError(f"unsupported destination_type: {wf.destination_type}")

    def _worker_loop(self) -> None:
        while True:
            run_id = self._queue.get()
            try:
                if run_id is None:
                    return
                self._execute_run(run_id)
            finally:
                self._queue.task_done()

    def _execute_run(self, run_id: str) -> None:
        with self._lock:
            run = self._runs.get(run_id)
            if run is None or run.status == "cancelled":
                return
            wf = self._workflows.get(run.workflow_id)
            if wf is None:
                run.status = "failed"
                run.error = "workflow definition was deleted"
                return
            wf = replace(wf)
            run.status = "running"
            run.updated_at = _utc_now_iso()
            run.updated_monotonic = time.monotonic()

        try:
            inputs = self._collect_inputs(wf)
        except Exception as exc:
            self._log(run_id, f"Source discovery failed: {exc}")
            with self._lock:
                run = self._runs.get(run_id)
                if run is not None and run.status != "cancelled":
                    run.status = "failed"
                    run.error = str(exc)
                    run.updated_at = _utc_now_iso()
                    run.updated_monotonic = time.monotonic()
            return

        with self._lock:
            run = self._runs.get(run_id)
            if run is None or run.status == "cancelled":
                return
            run.total_pages = len(inputs)
            run.pages = [
                WorkflowRunPage(
                    filename=Path(val).name or f"page_{idx + 1:03d}.png",
                    source=val,
                )
                for idx, (_, val) in enumerate(inputs)
            ]
        self._log(run_id, f"Discovered {len(inputs)} input page(s)")

        pipe_cfg = wf.pipeline_config
        fail_fast = bool(pipe_cfg.get("fail_fast", False))
        archive_entries: list[tuple[str, bytes]] = []
        manifest_pages: list[dict[str, Any]] = []
        aborted = False

        for idx, (kind, value) in enumerate(inputs):
            with self._lock:
                run = self._runs.get(run_id)
                if run is None or run.status == "cancelled":
                    return
                if aborted:
                    run.pages[idx].status = "skipped"
                    continue
                run.pages[idx].status = "running"

            try:
                src_name, page_bytes = self._fetch_page_bytes(kind, value)
                out_name = _sanitize_filename(src_name, f"page_{idx + 1:03d}")
                req = TranslationRequest(
                    page_bytes=page_bytes,
                    target_lang=pipe_cfg["target_lang"],
                    source_lang=pipe_cfg.get("source_lang"),
                    extra_context=pipe_cfg.get("extra_context"),
                    ocr_retry=pipe_cfg.get("ocr_retry"),
                    allow_v2_languages=True,
                    glossary=pipe_cfg.get("glossary"),
                    inpaint_model=pipe_cfg.get("inpaint_model"),
                    font_family=pipe_cfg.get("font_family"),
                )
                with self._pipeline_lock:
                    result = self._pipeline.translate(req)

                meta = {
                    "filename": out_name,
                    "source": value,
                    "status": "completed",
                    "detected_source_lang": result.detected_source_lang,
                    "text_block_count": result.text_block_count,
                }
                dest_ref = self._deliver_page(
                    wf, run_id, out_name, result.png_bytes, meta, archive_entries
                )
                meta["destination_ref"] = dest_ref
                manifest_pages.append(meta)

                with self._lock:
                    run = self._runs.get(run_id)
                    if run is None or run.status == "cancelled":
                        return
                    run.pages[idx].filename = out_name
                    run.pages[idx].status = "completed"
                    run.pages[idx].detected_source_lang = result.detected_source_lang
                    run.pages[idx].text_block_count = result.text_block_count
                    run.pages[idx].destination_ref = dest_ref
                    run.completed_pages += 1
                self._log(
                    run_id,
                    f"[{idx + 1}/{len(inputs)}] {out_name} -> {dest_ref} "
                    f"({result.text_block_count} blocks, lang={result.detected_source_lang or 'auto'})",
                )
            except (InvalidPageError, TranslationPipelineError, Exception) as exc:
                err_msg = str(exc) or type(exc).__name__
                manifest_pages.append({"source": value, "status": "failed", "error": err_msg})
                with self._lock:
                    run = self._runs.get(run_id)
                    if run is None or run.status == "cancelled":
                        return
                    run.pages[idx].status = "failed"
                    run.pages[idx].error = err_msg
                    run.failed_pages += 1
                    if fail_fast:
                        aborted = True
                self._log(run_id, f"[{idx + 1}/{len(inputs)}] FAILED {value}: {err_msg}")

        archive_bytes: bytes | None = None
        manifest_bytes = json.dumps(
            {
                "run_id": run_id,
                "workflow_id": wf.workflow_id,
                "workflow_name": wf.name,
                "pages": manifest_pages,
            },
            indent=2,
            ensure_ascii=False,
        ).encode("utf-8")

        if wf.destination_type == "archive" and archive_entries:
            buf = BytesIO()
            with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
                seen_names: set[str] = set()
                for name, data in archive_entries:
                    unique = name
                    counter = 2
                    while unique in seen_names:
                        unique = f"{Path(name).stem}_{counter}.png"
                        counter += 1
                    seen_names.add(unique)
                    zf.writestr(unique, data)
                zf.writestr("manifest.json", manifest_bytes)
            archive_bytes = buf.getvalue()
        elif wf.destination_type == "local_dir":
            try:
                out_dir = resolve_safe_workflow_path(
                    str(wf.destination_config.get("path") or ""), self._data_dir, create=True
                )
                (out_dir / "manifest.json").write_bytes(manifest_bytes)
            except Exception as exc:
                self._log(run_id, f"Warning: could not write manifest.json: {exc}")

        with self._lock:
            run = self._runs.get(run_id)
            if run is None or run.status == "cancelled":
                return
            run.archive_bytes = archive_bytes
            if run.completed_pages == 0:
                run.status = "failed"
                run.error = "all pages in workflow failed"
            elif run.failed_pages > 0 or aborted:
                run.status = "partial_failure"
            else:
                run.status = "completed"
            run.updated_at = _utc_now_iso()
            run.updated_monotonic = time.monotonic()
            run.logs.append(
                f"[{run.updated_at}] Finished with status={run.status} "
                f"({run.completed_pages}/{run.total_pages} succeeded)"
            )

    def shutdown(self, timeout: float = 2.0) -> None:
        with self._lock:
            worker = self._worker
            if worker is None or self._stopping:
                return
            self._stopping = True
            self._queue.put(None)
        worker.join(timeout=timeout)


_ = os  # keep os available if needed

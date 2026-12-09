"""Extensible workflow & scheduler automation engine backed by SQLite."""

from __future__ import annotations

import json
import os
import queue
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Literal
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

if TYPE_CHECKING:
    from .storage import Storage

SourceType = Literal["local_dir", "url_list", "command"]
DestinationType = Literal["archive", "local_dir", "webhook"]
TriggerType = Literal["manual", "interval", "cron", "watch"]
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
        "label": "Python / Shell script runner",
        "description": (
            "Write a Python or Bash script (or command) that prints image paths/URLs or saves "
            "images into $WORKFLOW_WORK_DIR (requires WORKFLOW_ALLOW_COMMANDS=true)."
        ),
        "fields": ["interpreter", "script", "command", "timeout_seconds"],
    },
]

DESTINATION_CAPABILITIES: list[dict[str, Any]] = [
    {
        "type": "archive",
        "label": "Downloadable .zip / .cbz archive",
        "description": "Bundle translated PNGs and manifest.json on disk for download.",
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

TRIGGER_CAPABILITIES: list[dict[str, Any]] = [
    {"type": "manual", "label": "Manual run only"},
    {"type": "interval", "label": "Interval timer (every N minutes)"},
    {"type": "cron", "label": "Cron schedule (5-field UTC)"},
    {"type": "watch", "label": "Folder watcher (new images only)"},
]


_CONTEXT_HINT_NAMES = ("agent.md", "agents.md", "context.md", "hints.md", "translation.md", "readme.md")
_CONTEXT_GLOSSARY_NAMES = ("glossary.json", "terms.json")
_MAX_CONTEXT_FILE_BYTES = 256 * 1024


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_now_iso() -> str:
    return _utc_now().isoformat()


def _sanitize_filename(name: str, fallback: str) -> str:
    stem = Path(name).stem or fallback
    safe_stem = _SAFE_NAME_RE.sub("_", stem).strip("._") or fallback
    return f"{safe_stem}.png"


def _parse_cron_field(expr: str, min_val: int, max_val: int) -> set[int]:
    values: set[int] = set()
    for part in expr.split(","):
        part = part.strip()
        if not part:
            raise ValueError(f"empty cron part in {expr!r}")
        if "/" in part:
            base, step_raw = part.split("/", 1)
            step = int(step_raw)
            if step <= 0:
                raise ValueError("cron step must be positive")
        else:
            base, step = part, 1

        if base == "*":
            start, end = min_val, max_val
        elif "-" in base:
            lo_raw, hi_raw = base.split("-", 1)
            start, end = int(lo_raw), int(hi_raw)
            if start < min_val or end > max_val or start > end:
                raise ValueError(f"cron range out of bounds: {part!r}")
        else:
            val = int(base)
            if val < min_val or val > max_val:
                raise ValueError(f"cron value out of bounds: {val}")
            if step == 1:
                values.add(val)
                continue
            start, end = val, max_val

        values.update(range(start, end + 1, step))
    if not values:
        raise ValueError(f"cron field matched nothing: {expr!r}")
    return values


def parse_cron_expression(expr: str) -> tuple[set[int], set[int], set[int], set[int], set[int]]:
    """Parse a 5-field ``min hour dom month dow`` cron expression."""
    fields = (expr or "").strip().split()
    if len(fields) != 5:
        raise ValueError("cron expression must have 5 space-separated fields (min hour dom month dow)")
    minutes = _parse_cron_field(fields[0], 0, 59)
    hours = _parse_cron_field(fields[1], 0, 23)
    dom = _parse_cron_field(fields[2], 1, 31)
    months = _parse_cron_field(fields[3], 1, 12)
    dow_raw = _parse_cron_field(fields[4], 0, 7)
    dow = {(0 if d == 7 else d) for d in dow_raw}
    return minutes, hours, dom, months, dow


def cron_matches(parsed: tuple[set[int], set[int], set[int], set[int], set[int]], dt: datetime) -> bool:
    minutes, hours, dom, months, dow = parsed
    py_dow = (dt.weekday() + 1) % 7  # Sunday=0 .. Saturday=6
    return (
        dt.minute in minutes
        and dt.hour in hours
        and dt.day in dom
        and dt.month in months
        and py_dow in dow
    )


def compute_next_cron_run(expr: str, after: datetime) -> datetime:
    parsed = parse_cron_expression(expr)
    candidate = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
    # Search up to 31 days ahead in 1-minute increments.
    for _ in range(31 * 24 * 60):
        if cron_matches(parsed, candidate):
            return candidate
        candidate += timedelta(minutes=1)
    return after + timedelta(days=1)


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
    trigger_type: TriggerType = "manual"
    trigger_config: dict[str, Any] = field(default_factory=dict)
    enabled: bool = True
    last_run_at: str | None = None
    next_run_at: str | None = None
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
    trigger_reason: str = "manual"
    error: str | None = None
    logs: list[str] = field(default_factory=list)
    pages: list[WorkflowRunPage] = field(default_factory=list)
    archive_format: str = "zip"
    archive_path: str | None = None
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
        raise ValueError("script/command hooks require WORKFLOW_ALLOW_COMMANDS=true")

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
        script = str(source_config.get("script") or "").strip()
        cmd = str(source_config.get("command") or "").strip()
        if not script and not cmd:
            raise ValueError("command source requires either a script body or a command")
        interpreter = str(source_config.get("interpreter") or "python").strip().lower()
        if interpreter not in {"python", "bash"}:
            raise ValueError("script interpreter must be 'python' or 'bash'")
        source_config["interpreter"] = interpreter
        source_config["script"] = script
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

    trigger_type = str(payload.get("trigger_type") or "manual").strip()
    if trigger_type not in {"manual", "interval", "cron", "watch"}:
        raise ValueError(f"unsupported trigger_type: {trigger_type!r}")
    trigger_config = dict(payload.get("trigger_config") or {})
    if trigger_type == "interval":
        interval_minutes = max(1, int(trigger_config.get("interval_minutes") or 15))
        trigger_config = {"interval_minutes": interval_minutes}
    elif trigger_type == "cron":
        cron_expr = str(trigger_config.get("cron") or "").strip()
        parse_cron_expression(cron_expr)
        trigger_config = {"cron": cron_expr}
    elif trigger_type == "watch":
        if source_type != "local_dir":
            raise ValueError("folder watcher trigger requires source_type='local_dir'")
        poll_seconds = max(5, int(trigger_config.get("poll_seconds") or 15))
        trigger_config = {"poll_seconds": poll_seconds}
    else:
        trigger_config = {}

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

    # B-read context injection: optional explicit files (under data dir) and auto-detect from source folder.
    raw_ctx = pipe.get("context_files")
    ctx_files: list[str] = []
    if isinstance(raw_ctx, str):
        raw_ctx = [s.strip() for s in raw_ctx.splitlines() if s.strip()]
    if raw_ctx is not None:
        if not isinstance(raw_ctx, list):
            raise ValueError("pipeline_config.context_files must be a list of paths")
        for item in raw_ctx:
            p = str(item or "").strip()
            if not p:
                continue
            resolve_safe_workflow_path(p, data_dir, create=False)
            ctx_files.append(p)

    normalized_pipe = {
        "target_lang": target_lang,
        "source_lang": source_lang,
        "inpaint_model": inpaint_model,
        "font_family": str(pipe.get("font_family") or "").strip() or None,
        "ocr_retry": pipe.get("ocr_retry"),
        "extra_context": str(pipe.get("extra_context") or "").strip() or None,
        "glossary": glossary,
        "fail_fast": bool(pipe.get("fail_fast", False)),
        "context_files": ctx_files,
        "auto_context": bool(pipe.get("auto_context", True)),
    }

    return {
        "name": name,
        "description": str(payload.get("description") or "").strip(),
        "source_type": source_type,
        "source_config": source_config,
        "destination_type": destination_type,
        "destination_config": destination_config,
        "pipeline_config": normalized_pipe,
        "trigger_type": trigger_type,
        "trigger_config": trigger_config,
        "enabled": bool(payload.get("enabled", True)),
    }


def _compute_next_run_iso(
    trigger_type: str,
    trigger_config: dict[str, Any],
    *,
    enabled: bool,
    now: datetime | None = None,
) -> str | None:
    if not enabled or trigger_type == "manual":
        return None
    ref = now or _utc_now()
    if trigger_type == "interval":
        mins = max(1, int(trigger_config.get("interval_minutes") or 15))
        return (ref + timedelta(minutes=mins)).isoformat()
    if trigger_type == "cron":
        return compute_next_cron_run(str(trigger_config.get("cron") or "0 * * * *"), ref).isoformat()
    if trigger_type == "watch":
        secs = max(5, int(trigger_config.get("poll_seconds") or 15))
        return (ref + timedelta(seconds=secs)).isoformat()
    return None


class WorkflowManager:
    """Manages saved workflows, triggers/scheduler, and sequential background runs."""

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
        storage: "Storage | None" = None,
        scheduler_poll_seconds: float = 5.0,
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
        self._storage = storage
        self._scheduler_poll_seconds = max(0.5, float(scheduler_poll_seconds))

        self._lock = threading.Lock()
        self._workflows: dict[str, WorkflowDefinition] = {}
        self._runs: dict[str, WorkflowRunRecord] = {}
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._worker: threading.Thread | None = None
        self._scheduler_stop = threading.Event()
        self._scheduler_thread: threading.Thread | None = None
        self._stopping = False
        self._store_path = self._data_dir / "workflows.json"
        self._load_definitions()

    def _load_definitions(self) -> None:
        if self._storage is not None:
            for item in self._storage.list_workflows():
                try:
                    wf = WorkflowDefinition(**item)
                    self._workflows[wf.workflow_id] = wf
                except TypeError:
                    continue
            for run_row in self._storage.list_workflow_runs():
                try:
                    pages = [WorkflowRunPage(**p) for p in run_row.pop("pages", [])]
                    rec = WorkflowRunRecord(
                        created_monotonic=0.0,
                        updated_monotonic=0.0,
                        pages=pages,
                        **run_row,
                    )
                    self._runs[rec.run_id] = rec
                except TypeError:
                    continue
            return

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

    def _persist_workflow_locked(self, wf: WorkflowDefinition) -> None:
        if self._storage is not None:
            self._storage.upsert_workflow(asdict(wf))
            return
        self._data_dir.mkdir(parents=True, exist_ok=True)
        payload = [asdict(item) for item in self._workflows.values()]
        self._store_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    def _persist_run(self, run: WorkflowRunRecord) -> None:
        if self._storage is None:
            return
        self._storage.upsert_workflow_run(
            {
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
                "archive_path": run.archive_path,
                "error": run.error,
                "logs": list(run.logs),
                "pages": [asdict(p) for p in run.pages],
                "created_at": run.created_at,
                "updated_at": run.updated_at,
            }
        )

    def capabilities(self) -> dict[str, Any]:
        return {
            "data_dir": str(self._data_dir),
            "allow_commands": self._allow_commands,
            "sources": SOURCE_CAPABILITIES,
            "destinations": DESTINATION_CAPABILITIES,
            "triggers": TRIGGER_CAPABILITIES,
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
        now = _utc_now()
        now_iso = now.isoformat()
        with self._lock:
            wf_id = (workflow_id or str(payload.get("workflow_id") or "")).strip() or uuid.uuid4().hex[:12]
            existing = self._workflows.get(wf_id)
            next_run = _compute_next_run_iso(
                normalized["trigger_type"],
                normalized["trigger_config"],
                enabled=normalized["enabled"],
                now=now,
            )
            wf = WorkflowDefinition(
                workflow_id=wf_id,
                last_run_at=existing.last_run_at if existing else None,
                next_run_at=next_run,
                created_at=existing.created_at if existing else now_iso,
                updated_at=now_iso,
                **normalized,
            )
            self._workflows[wf_id] = wf
            self._persist_workflow_locked(wf)
            if wf.enabled and wf.trigger_type != "manual":
                self._ensure_scheduler_locked()
            return replace(wf)

    def delete_workflow(self, workflow_id: str) -> bool:
        with self._lock:
            if workflow_id not in self._workflows:
                return False
            del self._workflows[workflow_id]
            if self._storage is not None:
                self._storage.delete_workflow(workflow_id)
            else:
                self._data_dir.mkdir(parents=True, exist_ok=True)
                self._store_path.write_text(
                    json.dumps([asdict(item) for item in self._workflows.values()], indent=2),
                    encoding="utf-8",
                )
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

    def _ensure_scheduler_locked(self) -> None:
        if self._scheduler_thread is None or not self._scheduler_thread.is_alive():
            self._scheduler_stop.clear()
            self._scheduler_thread = threading.Thread(
                target=self._scheduler_loop,
                name="scanflow-workflow-scheduler",
                daemon=True,
            )
            self._scheduler_thread.start()

    def start_scheduler(self) -> None:
        """Start the background workflow scheduler if any automated workflow exists."""
        with self._lock:
            if any(wf.enabled and wf.trigger_type != "manual" for wf in self._workflows.values()):
                self._ensure_scheduler_locked()

    def _scheduler_loop(self) -> None:
        while not self._scheduler_stop.wait(self._scheduler_poll_seconds):
            self.tick_scheduler()

    def tick_scheduler(self, now: datetime | None = None) -> list[str]:
        """Evaluate due scheduled/watcher workflows and enqueue runs as needed."""
        ref = now or _utc_now()
        triggered_runs: list[str] = []
        with self._lock:
            due = []
            for wf in self._workflows.values():
                if not wf.enabled or wf.trigger_type == "manual":
                    continue
                if wf.next_run_at is None:
                    wf.next_run_at = _compute_next_run_iso(
                        wf.trigger_type, wf.trigger_config, enabled=True, now=ref
                    )
                    self._persist_workflow_locked(wf)
                    continue
                try:
                    due_dt = datetime.fromisoformat(wf.next_run_at)
                except ValueError:
                    due_dt = ref
                if ref >= due_dt:
                    due.append(wf)

        for wf in due:
            try:
                if wf.trigger_type == "watch":
                    # Only enqueue a run if unseen/updated files actually exist.
                    unseen = self._discover_unseen_watch_files(wf)
                    with self._lock:
                        cur = self._workflows.get(wf.workflow_id)
                        if cur is not None:
                            cur.next_run_at = _compute_next_run_iso(
                                cur.trigger_type, cur.trigger_config, enabled=cur.enabled, now=ref
                            )
                            self._persist_workflow_locked(cur)
                    if not unseen:
                        continue
                run = self.submit_run(wf.workflow_id, trigger_reason=wf.trigger_type)
                triggered_runs.append(run.run_id)
            except Exception:
                continue
        return triggered_runs

    def _discover_unseen_watch_files(self, wf: WorkflowDefinition) -> list[Path]:
        folder = resolve_safe_workflow_path(
            str(wf.source_config.get("path") or ""), self._data_dir, create=False
        )
        if not folder.is_dir():
            return []
        seen = self._storage.get_seen_files(wf.workflow_id) if self._storage is not None else {}
        files = sorted(
            (p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in _IMAGE_EXTENSIONS),
            key=lambda p: _natural_sort_key(p.name),
        )
        fresh: list[Path] = []
        for path in files:
            st = path.stat()
            prev = seen.get(path.name)
            if prev is None or prev != (int(st.st_mtime_ns), int(st.st_size)):
                fresh.append(path)
        return fresh

    def _prune_expired_runs_locked(self, now_mono: float) -> None:
        if self._storage is not None:
            return
        expired = [
            run_id
            for run_id, run in self._runs.items()
            if run.status in _FINISHED_STATUSES
            and (now_mono - run.updated_monotonic) >= self._run_ttl_seconds
        ]
        for run_id in expired:
            del self._runs[run_id]

    def submit_run(self, workflow_id: str, *, trigger_reason: str = "manual") -> WorkflowRunRecord:
        now = _utc_now()
        now_mono = time.monotonic()
        now_iso = now.isoformat()
        with self._lock:
            self._prune_expired_runs_locked(now_mono)
            wf = self._workflows.get(workflow_id)
            if wf is None:
                raise KeyError(workflow_id)
            active = sum(1 for run in self._runs.values() if run.status in {"queued", "running"})
            if active >= self._max_queued_runs:
                raise JobQueueFullError("workflow run queue is full")

            wf.last_run_at = now_iso
            wf.next_run_at = _compute_next_run_iso(
                wf.trigger_type, wf.trigger_config, enabled=wf.enabled, now=now
            )
            self._persist_workflow_locked(wf)

            run_id = uuid.uuid4().hex
            fmt = str(wf.destination_config.get("format") or "zip")
            record = WorkflowRunRecord(
                run_id=run_id,
                workflow_id=wf.workflow_id,
                workflow_name=wf.name,
                status="queued",
                trigger_reason=trigger_reason,
                total_pages=0,
                completed_pages=0,
                failed_pages=0,
                destination_type=wf.destination_type,
                created_at=now_iso,
                updated_at=now_iso,
                created_monotonic=now_mono,
                updated_monotonic=now_mono,
                archive_format=fmt if fmt in {"zip", "cbz"} else "zip",
                logs=[
                    f"[{now_iso}] Queued workflow '{wf.name}' ({trigger_reason}: {wf.source_type} -> {wf.destination_type})"
                ],
            )
            self._runs[run_id] = record
            self._persist_run(record)
            self._ensure_worker_locked()
            self._queue.put(run_id)
            return self._snapshot_run(record, include_bytes=False)

    def list_runs(self) -> list[WorkflowRunRecord]:
        now_mono = time.monotonic()
        with self._lock:
            self._prune_expired_runs_locked(now_mono)
            runs = sorted(self._runs.values(), key=lambda r: r.created_at, reverse=True)
            return [self._snapshot_run(r, include_bytes=False) for r in runs]

    def get_run(self, run_id: str, *, include_bytes: bool = False) -> WorkflowRunRecord | None:
        now_mono = time.monotonic()
        with self._lock:
            self._prune_expired_runs_locked(now_mono)
            run = self._runs.get(run_id)
            if run is None:
                return None
            snap = self._snapshot_run(run, include_bytes=include_bytes)
        if include_bytes and snap.archive_bytes is None and snap.archive_path:
            arc_file = Path(snap.archive_path)
            if arc_file.is_file():
                snap.archive_bytes = arc_file.read_bytes()
        return snap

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
                if self._storage is not None:
                    self._storage.delete_workflow_run(run_id)
                if snap.archive_path:
                    try:
                        Path(snap.archive_path).unlink(missing_ok=True)
                    except OSError:
                        pass
                return snap
            run.status = "cancelled"
            run.archive_bytes = None
            run.updated_at = _utc_now_iso()
            run.updated_monotonic = now_mono
            run.logs.append(f"[{run.updated_at}] Run cancelled by user")
            self._persist_run(run)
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
                self._persist_run(run)

    def _run_source_script(
        self, wf: WorkflowDefinition, work_dir: Path
    ) -> tuple[list[tuple[str, str]], str]:
        if not self._allow_commands:
            raise ValueError("script/command hooks are disabled (WORKFLOW_ALLOW_COMMANDS=false)")

        script_body = str(wf.source_config.get("script") or "").strip()
        cmd_str = str(wf.source_config.get("command") or "").strip()
        interpreter = str(wf.source_config.get("interpreter") or "python").strip().lower()
        timeout = float(wf.source_config.get("timeout_seconds") or 30.0)

        self._data_dir.mkdir(parents=True, exist_ok=True)
        work_dir.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env["WORKFLOW_ID"] = wf.workflow_id
        env["WORKFLOW_DATA_DIR"] = str(self._data_dir.resolve())
        env["WORKFLOW_WORK_DIR"] = str(work_dir.resolve())

        if script_body:
            scripts_dir = self._data_dir / "scripts"
            scripts_dir.mkdir(parents=True, exist_ok=True)
            ext = ".py" if interpreter == "python" else ".sh"
            script_path = scripts_dir / f"{wf.workflow_id}{ext}"
            script_path.write_text(script_body, encoding="utf-8")
            argv = [sys.executable if interpreter == "python" else "bash", str(script_path)]
        else:
            argv = shlex.split(cmd_str)

        proc = subprocess.run(
            argv,
            cwd=str(self._data_dir),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        stdout = (proc.stdout or "").strip()
        stderr = (proc.stderr or "").strip()
        if proc.returncode != 0:
            raise RuntimeError(f"source script exited {proc.returncode}: {stderr[:400]}")

        items: list[tuple[str, str]] = []
        seen_values: set[str] = set()
        for raw_line in stdout.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith(("http://", "https://")):
                if line not in seen_values:
                    items.append(("url", line))
                    seen_values.add(line)
            else:
                safe_path = resolve_safe_workflow_path(line, self._data_dir, create=False)
                key = str(safe_path)
                if key not in seen_values:
                    items.append(("file", key))
                    seen_values.add(key)

        # Also pick up any image files dropped directly into $WORKFLOW_WORK_DIR.
        if work_dir.is_dir():
            for path in sorted(
                (p for p in work_dir.iterdir() if p.is_file() and p.suffix.lower() in _IMAGE_EXTENSIONS),
                key=lambda p: _natural_sort_key(p.name),
            ):
                key = str(path.resolve())
                if key not in seen_values:
                    items.append(("file", key))
                    seen_values.add(key)

        return items, stdout

    def test_source(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Dry-run source discovery for a workflow payload without running translation."""
        normalized = validate_workflow_payload(
            payload, data_dir=self._data_dir, allow_commands=self._allow_commands
        )
        temp_wf = WorkflowDefinition(
            workflow_id=(str(payload.get("workflow_id") or "").strip() or "preview"),
            **normalized,
        )
        work_dir = self._data_dir / "_scratch" / f"preview_{uuid.uuid4().hex[:8]}"
        try:
            items, stdout = self._collect_inputs(temp_wf, work_dir=work_dir, only_unseen=False)
            return {
                "count": len(items),
                "items": [{"kind": kind, "value": value} for kind, value in items],
                "stdout": stdout[:2000],
            }
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    def _resolve_context(self, wf: WorkflowDefinition) -> tuple[str | None, dict[str, str] | None, list[str]]:
        """Resolve read-only context hints/glossary for a workflow run (B-read)."""
        pipe = wf.pipeline_config or {}
        base_extra = str(pipe.get("extra_context") or "").strip() or None
        glossary: dict[str, str] = dict(pipe.get("glossary") or {})

        candidates: list[Path] = []
        seen: set[str] = set()

        def add(path: Path) -> None:
            key = str(path.resolve()) if path.exists() else str(path)
            if key in seen:
                return
            seen.add(key)
            candidates.append(path)

        # Explicit context files (relative to workflow data dir).
        for raw in (pipe.get("context_files") or []):
            try:
                add(resolve_safe_workflow_path(str(raw), self._data_dir, create=False))
            except Exception:
                continue

        # Auto-detect from local source folder.
        if pipe.get("auto_context", True) and wf.source_type == "local_dir":
            folder = resolve_safe_workflow_path(
                str((wf.source_config or {}).get("path") or ""), self._data_dir, create=False
            )
            if folder.is_dir():
                by_lower = {p.name.lower(): p for p in folder.iterdir() if p.is_file()}
                for name in (*_CONTEXT_HINT_NAMES, *_CONTEXT_GLOSSARY_NAMES):
                    p = by_lower.get(name)
                    if p is not None:
                        add(p)

        parts: list[str] = []
        logs: list[str] = []
        if base_extra:
            parts.append(base_extra)
        for path in candidates:
            if not path.is_file():
                logs.append(f"context: skipped missing file {path.name}")
                continue
            try:
                size = path.stat().st_size
                if size > _MAX_CONTEXT_FILE_BYTES:
                    logs.append(f"context: skipped {path.name} (too large: {size} bytes)")
                    continue
                text = path.read_text(encoding="utf-8", errors="replace").strip()
            except Exception as exc:
                logs.append(f"context: could not read {path.name}: {exc}")
                continue
            if not text:
                continue
            if path.suffix.lower() == ".json" and path.name.lower() in _CONTEXT_GLOSSARY_NAMES:
                try:
                    data = json.loads(text)
                    if isinstance(data, dict):
                        added = 0
                        for k, v in data.items():
                            if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip():
                                glossary.setdefault(k.strip(), v.strip())
                                added += 1
                        logs.append(f"context: loaded glossary {path.name} ({added} terms)")
                        continue
                except Exception:
                    # fall through to treat as plain text hint
                    pass
            parts.append(f"## Context file: {path.name}\n{text}")
            logs.append(f"context: loaded hints {path.name}")

        extra = "\n\n".join(p for p in parts if p).strip() or None
        return extra, (glossary or None), logs

    def _collect_inputs(
        self,
        wf: WorkflowDefinition,
        *,
        work_dir: Path,
        only_unseen: bool,
    ) -> tuple[list[tuple[str, str]], str]:
        items: list[tuple[str, str]] = []
        stdout = ""
        if wf.source_type == "local_dir":
            if only_unseen:
                files = self._discover_unseen_watch_files(wf)
            else:
                folder = resolve_safe_workflow_path(
                    str(wf.source_config.get("path") or ""), self._data_dir, create=False
                )
                if not folder.is_dir():
                    raise ValueError(f"source directory does not exist: {folder}")
                files = sorted(
                    (
                        p
                        for p in folder.iterdir()
                        if p.is_file() and p.suffix.lower() in _IMAGE_EXTENSIONS
                    ),
                    key=lambda p: _natural_sort_key(p.name),
                )
            items = [("file", str(p)) for p in files]
        elif wf.source_type == "url_list":
            items = [("url", str(u)) for u in (wf.source_config.get("urls") or [])]
        elif wf.source_type == "command":
            items, stdout = self._run_source_script(wf, work_dir)

        if not items:
            raise ValueError("workflow source produced 0 input pages")
        if len(items) > self._max_batch_pages:
            raise ValueError(
                f"workflow source returned {len(items)} pages (limit {self._max_batch_pages})"
            )
        return items, stdout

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
                self._persist_run(run)
                return
            wf = replace(wf)
            run.status = "running"
            run.updated_at = _utc_now_iso()
            run.updated_monotonic = time.monotonic()
            self._persist_run(run)

        work_dir = self._data_dir / "_scratch" / run_id
        try:
            only_unseen = run.trigger_reason == "watch" and wf.source_type == "local_dir"
            inputs, script_stdout = self._collect_inputs(
                wf, work_dir=work_dir, only_unseen=only_unseen
            )
        except Exception as exc:
            self._log(run_id, f"Source discovery failed: {exc}")
            with self._lock:
                run = self._runs.get(run_id)
                if run is not None and run.status != "cancelled":
                    run.status = "failed"
                    run.error = str(exc)
                    run.updated_at = _utc_now_iso()
                    run.updated_monotonic = time.monotonic()
                    self._persist_run(run)
            shutil.rmtree(work_dir, ignore_errors=True)
            return

        with self._lock:
            run = self._runs.get(run_id)
            if run is None or run.status == "cancelled":
                shutil.rmtree(work_dir, ignore_errors=True)
                return
            run.total_pages = len(inputs)
            run.pages = [
                WorkflowRunPage(
                    filename=Path(val).name or f"page_{idx + 1:03d}.png",
                    source=val,
                )
                for idx, (_, val) in enumerate(inputs)
            ]
            self._persist_run(run)
        if script_stdout:
            self._log(run_id, f"Script stdout: {script_stdout[:300]}")
        self._log(run_id, f"Discovered {len(inputs)} input page(s)")

        pipe_cfg = dict(wf.pipeline_config)
        # B-read context injection (read-only hints/glossary).
        try:
            ctx_extra, ctx_glossary, ctx_logs = self._resolve_context(wf)
            for msg in ctx_logs:
                self._log(run_id, msg)
            if ctx_extra:
                pipe_cfg["extra_context"] = ctx_extra
            if ctx_glossary:
                pipe_cfg["glossary"] = ctx_glossary
        except Exception as exc:
            self._log(run_id, f"context: resolution failed ({exc}); continuing with configured context")

        fail_fast = bool(pipe_cfg.get("fail_fast", False))
        archive_entries: list[tuple[str, bytes]] = []
        manifest_pages: list[dict[str, Any]] = []
        aborted = False

        try:
            for idx, (kind, value) in enumerate(inputs):
                with self._lock:
                    run = self._runs.get(run_id)
                    if run is None or run.status == "cancelled":
                        return
                    if aborted:
                        run.pages[idx].status = "skipped"
                        self._persist_run(run)
                        continue
                    run.pages[idx].status = "running"
                    self._persist_run(run)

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

                    if kind == "file" and self._storage is not None and wf.source_type == "local_dir":
                        p = Path(value)
                        if p.is_file():
                            st = p.stat()
                            self._storage.mark_seen_file(
                                wf.workflow_id, p.name, int(st.st_mtime_ns), int(st.st_size)
                            )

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
                        self._persist_run(run)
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
                        self._persist_run(run)
                    self._log(run_id, f"[{idx + 1}/{len(inputs)}] FAILED {value}: {err_msg}")
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

        archive_bytes: bytes | None = None
        archive_path: str | None = None
        manifest_bytes = json.dumps(
            {
                "run_id": run_id,
                "workflow_id": wf.workflow_id,
                "workflow_name": wf.name,
                "trigger_reason": run.trigger_reason,
                "pages": manifest_pages,
            },
            indent=2,
            ensure_ascii=False,
        ).encode("utf-8")

        if wf.destination_type == "archive" and archive_entries:
            from io import BytesIO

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
            if self._storage is not None:
                arc_dir = self._data_dir / "archives"
                arc_dir.mkdir(parents=True, exist_ok=True)
                ext = run.archive_format or "zip"
                arc_file = arc_dir / f"{run_id}.{ext}"
                arc_file.write_bytes(archive_bytes)
                archive_path = str(arc_file)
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
            run.archive_path = archive_path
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
            self._persist_run(run)

    def shutdown(self, timeout: float = 2.0) -> None:
        self._scheduler_stop.set()
        if self._scheduler_thread is not None and self._scheduler_thread.is_alive():
            self._scheduler_thread.join(timeout=timeout)
        with self._lock:
            worker = self._worker
            if worker is None or self._stopping:
                return
            self._stopping = True
            self._queue.put(None)
        worker.join(timeout=timeout)

"""SQLite persistence layer for API tokens, settings, fonts, workflows, and history."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class Storage:
    """Thread-safe SQLite store supporting disk persistence or ``:memory:`` for tests."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else None
        self._lock = threading.RLock()
        if self.db_path is not None:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
        else:
            conn = sqlite3.connect(":memory:", check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON;")
        self._conn = conn
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS api_tokens (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    prefix TEXT NOT NULL,
                    token_hash TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL,
                    last_used_at TEXT
                );

                CREATE TABLE IF NOT EXISTS runtime_settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS custom_fonts (
                    id TEXT PRIMARY KEY,
                    family TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    scripts_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS workflows (
                    workflow_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    source_type TEXT NOT NULL,
                    source_config_json TEXT NOT NULL,
                    destination_type TEXT NOT NULL,
                    destination_config_json TEXT NOT NULL,
                    pipeline_config_json TEXT NOT NULL,
                    trigger_type TEXT NOT NULL DEFAULT 'manual',
                    trigger_config_json TEXT NOT NULL DEFAULT '{}',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    last_run_at TEXT,
                    next_run_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS workflow_runs (
                    run_id TEXT PRIMARY KEY,
                    workflow_id TEXT NOT NULL,
                    workflow_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    trigger_reason TEXT NOT NULL DEFAULT 'manual',
                    total_pages INTEGER NOT NULL DEFAULT 0,
                    completed_pages INTEGER NOT NULL DEFAULT 0,
                    failed_pages INTEGER NOT NULL DEFAULT 0,
                    destination_type TEXT NOT NULL,
                    archive_format TEXT NOT NULL DEFAULT 'zip',
                    archive_path TEXT,
                    error TEXT,
                    logs_json TEXT NOT NULL DEFAULT '[]',
                    pages_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS workflow_seen_files (
                    workflow_id TEXT NOT NULL,
                    file_key TEXT NOT NULL,
                    mtime_ns INTEGER NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    seen_at TEXT NOT NULL,
                    PRIMARY KEY (workflow_id, file_key)
                );

                CREATE TABLE IF NOT EXISTS job_history (
                    job_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    detected_source_lang TEXT,
                    text_block_count INTEGER,
                    inpaint_model TEXT,
                    font_family TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS batch_history (
                    batch_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    total_pages INTEGER NOT NULL,
                    completed_pages INTEGER NOT NULL,
                    failed_pages INTEGER NOT NULL,
                    fail_fast INTEGER NOT NULL DEFAULT 0,
                    output_format TEXT NOT NULL DEFAULT 'zip',
                    error TEXT,
                    pages_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------ API TOKENS ------------------------------

    def create_api_token(self, name: str) -> dict[str, Any]:
        clean_name = (name or "").strip() or "API Token"
        raw_token = f"sf_{secrets.token_hex(24)}"
        token_id = uuid.uuid4().hex[:12]
        prefix = raw_token[:10]
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO api_tokens (id, name, prefix, token_hash, created_at, last_used_at)
                VALUES (?, ?, ?, ?, ?, NULL)
                """,
                (token_id, clean_name, prefix, _hash_token(raw_token), now),
            )
            self._conn.commit()
        return {
            "id": token_id,
            "name": clean_name,
            "prefix": prefix,
            "token": raw_token,
            "created_at": now,
            "last_used_at": None,
        }

    def list_api_tokens(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, name, prefix, created_at, last_used_at FROM api_tokens ORDER BY created_at DESC"
            ).fetchall()
            return [dict(row) for row in rows]

    def has_api_tokens(self) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT 1 FROM api_tokens LIMIT 1").fetchone()
            return row is not None

    def is_api_token_valid(self, candidate: str) -> bool:
        if not candidate:
            return False
        candidate_hash = _hash_token(candidate)
        with self._lock:
            rows = self._conn.execute("SELECT id, token_hash FROM api_tokens").fetchall()
            for row in rows:
                if hmac.compare_digest(candidate_hash, row["token_hash"]):
                    return True
            return False

    def touch_api_token(self, candidate: str) -> None:
        if not candidate:
            return
        candidate_hash = _hash_token(candidate)
        with self._lock:
            rows = self._conn.execute("SELECT id, token_hash FROM api_tokens").fetchall()
            for row in rows:
                if hmac.compare_digest(candidate_hash, row["token_hash"]):
                    self._conn.execute(
                        "UPDATE api_tokens SET last_used_at = ? WHERE id = ?",
                        (utc_now_iso(), row["id"]),
                    )
                    self._conn.commit()
                    return

    def verify_api_token(self, candidate: str) -> bool:
        if not self.is_api_token_valid(candidate):
            return False
        self.touch_api_token(candidate)
        return True

    def delete_api_token(self, token_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM api_tokens WHERE id = ?", (token_id,))
            self._conn.commit()
            return cur.rowcount > 0

    # --------------------------- RUNTIME SETTINGS ---------------------------

    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            rows = self._conn.execute("SELECT key, value_json FROM runtime_settings").fetchall()
            out: dict[str, Any] = {}
            for row in rows:
                try:
                    out[row["key"]] = json.loads(row["value_json"])
                except ValueError:
                    continue
            return out

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        with self._lock:
            for key, value in patch.items():
                if value is None:
                    self._conn.execute("DELETE FROM runtime_settings WHERE key = ?", (key,))
                else:
                    self._conn.execute(
                        """
                        INSERT INTO runtime_settings (key, value_json, updated_at)
                        VALUES (?, ?, ?)
                        ON CONFLICT(key) DO UPDATE SET
                            value_json = excluded.value_json,
                            updated_at = excluded.updated_at
                        """,
                        (key, json.dumps(value, ensure_ascii=False), now),
                    )
            self._conn.commit()
            return self.get_settings()

    # ----------------------------- CUSTOM FONTS -----------------------------

    def add_custom_font(
        self, *, family: str, filename: str, scripts: list[str]
    ) -> dict[str, Any]:
        font_id = uuid.uuid4().hex[:12]
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO custom_fonts (id, family, filename, scripts_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (font_id, family, filename, json.dumps(scripts), now),
            )
            self._conn.commit()
        return {
            "id": font_id,
            "family": family,
            "filename": filename,
            "scripts": scripts,
            "created_at": now,
        }

    def list_custom_fonts(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, family, filename, scripts_json, created_at FROM custom_fonts ORDER BY created_at DESC"
            ).fetchall()
            return [
                {
                    "id": r["id"],
                    "family": r["family"],
                    "filename": r["filename"],
                    "scripts": json.loads(r["scripts_json"]),
                    "created_at": r["created_at"],
                }
                for r in rows
            ]

    def get_custom_font(self, font_id: str) -> dict[str, Any] | None:
        with self._lock:
            r = self._conn.execute(
                "SELECT id, family, filename, scripts_json, created_at FROM custom_fonts WHERE id = ?",
                (font_id,),
            ).fetchone()
            if r is None:
                return None
            return {
                "id": r["id"],
                "family": r["family"],
                "filename": r["filename"],
                "scripts": json.loads(r["scripts_json"]),
                "created_at": r["created_at"],
            }

    def delete_custom_font(self, font_id: str) -> dict[str, Any] | None:
        with self._lock:
            existing = self.get_custom_font(font_id)
            if existing is None:
                return None
            self._conn.execute("DELETE FROM custom_fonts WHERE id = ?", (font_id,))
            self._conn.commit()
            return existing

    # ------------------------------ WORKFLOWS -------------------------------

    def upsert_workflow(self, wf: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO workflows (
                    workflow_id, name, description, source_type, source_config_json,
                    destination_type, destination_config_json, pipeline_config_json,
                    trigger_type, trigger_config_json, enabled, last_run_at, next_run_at,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(workflow_id) DO UPDATE SET
                    name = excluded.name,
                    description = excluded.description,
                    source_type = excluded.source_type,
                    source_config_json = excluded.source_config_json,
                    destination_type = excluded.destination_type,
                    destination_config_json = excluded.destination_config_json,
                    pipeline_config_json = excluded.pipeline_config_json,
                    trigger_type = excluded.trigger_type,
                    trigger_config_json = excluded.trigger_config_json,
                    enabled = excluded.enabled,
                    last_run_at = excluded.last_run_at,
                    next_run_at = excluded.next_run_at,
                    updated_at = excluded.updated_at
                """,
                (
                    wf["workflow_id"],
                    wf["name"],
                    wf.get("description", ""),
                    wf["source_type"],
                    json.dumps(wf.get("source_config", {}), ensure_ascii=False),
                    wf["destination_type"],
                    json.dumps(wf.get("destination_config", {}), ensure_ascii=False),
                    json.dumps(wf.get("pipeline_config", {}), ensure_ascii=False),
                    wf.get("trigger_type", "manual"),
                    json.dumps(wf.get("trigger_config", {}), ensure_ascii=False),
                    1 if wf.get("enabled", True) else 0,
                    wf.get("last_run_at"),
                    wf.get("next_run_at"),
                    wf["created_at"],
                    wf["updated_at"],
                ),
            )
            self._conn.commit()

    def _row_to_workflow(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "workflow_id": row["workflow_id"],
            "name": row["name"],
            "description": row["description"],
            "source_type": row["source_type"],
            "source_config": json.loads(row["source_config_json"]),
            "destination_type": row["destination_type"],
            "destination_config": json.loads(row["destination_config_json"]),
            "pipeline_config": json.loads(row["pipeline_config_json"]),
            "trigger_type": row["trigger_type"],
            "trigger_config": json.loads(row["trigger_config_json"]),
            "enabled": bool(row["enabled"]),
            "last_run_at": row["last_run_at"],
            "next_run_at": row["next_run_at"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def list_workflows(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM workflows ORDER BY created_at DESC"
            ).fetchall()
            return [self._row_to_workflow(row) for row in rows]

    def get_workflow(self, workflow_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM workflows WHERE workflow_id = ?", (workflow_id,)
            ).fetchone()
            return self._row_to_workflow(row) if row is not None else None

    def delete_workflow(self, workflow_id: str) -> bool:
        with self._lock:
            self._conn.execute(
                "DELETE FROM workflow_seen_files WHERE workflow_id = ?", (workflow_id,)
            )
            cur = self._conn.execute(
                "DELETE FROM workflows WHERE workflow_id = ?", (workflow_id,)
            )
            self._conn.commit()
            return cur.rowcount > 0

    def upsert_workflow_run(self, run: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO workflow_runs (
                    run_id, workflow_id, workflow_name, status, trigger_reason,
                    total_pages, completed_pages, failed_pages, destination_type,
                    archive_format, archive_path, error, logs_json, pages_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    status = excluded.status,
                    total_pages = excluded.total_pages,
                    completed_pages = excluded.completed_pages,
                    failed_pages = excluded.failed_pages,
                    archive_path = excluded.archive_path,
                    error = excluded.error,
                    logs_json = excluded.logs_json,
                    pages_json = excluded.pages_json,
                    updated_at = excluded.updated_at
                """,
                (
                    run["run_id"],
                    run["workflow_id"],
                    run["workflow_name"],
                    run["status"],
                    run.get("trigger_reason", "manual"),
                    int(run.get("total_pages", 0)),
                    int(run.get("completed_pages", 0)),
                    int(run.get("failed_pages", 0)),
                    run["destination_type"],
                    run.get("archive_format", "zip"),
                    run.get("archive_path"),
                    run.get("error"),
                    json.dumps(run.get("logs", []), ensure_ascii=False),
                    json.dumps(run.get("pages", []), ensure_ascii=False),
                    run["created_at"],
                    run["updated_at"],
                ),
            )
            self._conn.commit()

    def _row_to_run(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "run_id": row["run_id"],
            "workflow_id": row["workflow_id"],
            "workflow_name": row["workflow_name"],
            "status": row["status"],
            "trigger_reason": row["trigger_reason"],
            "total_pages": row["total_pages"],
            "completed_pages": row["completed_pages"],
            "failed_pages": row["failed_pages"],
            "destination_type": row["destination_type"],
            "archive_format": row["archive_format"],
            "archive_path": row["archive_path"],
            "error": row["error"],
            "logs": json.loads(row["logs_json"]),
            "pages": json.loads(row["pages_json"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def list_workflow_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM workflow_runs ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [self._row_to_run(row) for row in rows]

    def get_workflow_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM workflow_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            return self._row_to_run(row) if row is not None else None

    def delete_workflow_run(self, run_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM workflow_runs WHERE run_id = ?", (run_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def get_seen_files(self, workflow_id: str) -> dict[str, tuple[int, int]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT file_key, mtime_ns, size_bytes FROM workflow_seen_files WHERE workflow_id = ?",
                (workflow_id,),
            ).fetchall()
            return {r["file_key"]: (int(r["mtime_ns"]), int(r["size_bytes"])) for r in rows}

    def mark_seen_file(
        self, workflow_id: str, file_key: str, mtime_ns: int, size_bytes: int
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO workflow_seen_files (workflow_id, file_key, mtime_ns, size_bytes, seen_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(workflow_id, file_key) DO UPDATE SET
                    mtime_ns = excluded.mtime_ns,
                    size_bytes = excluded.size_bytes,
                    seen_at = excluded.seen_at
                """,
                (workflow_id, file_key, int(mtime_ns), int(size_bytes), utc_now_iso()),
            )
            self._conn.commit()

    # ------------------------- JOB & BATCH HISTORY --------------------------

    def upsert_job_history(self, job: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO job_history (
                    job_id, status, stage, detected_source_lang, text_block_count,
                    inpaint_model, font_family, error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    status = excluded.status,
                    stage = excluded.stage,
                    detected_source_lang = excluded.detected_source_lang,
                    text_block_count = excluded.text_block_count,
                    inpaint_model = excluded.inpaint_model,
                    font_family = excluded.font_family,
                    error = excluded.error,
                    updated_at = excluded.updated_at
                """,
                (
                    job["job_id"],
                    job["status"],
                    job["stage"],
                    job.get("detected_source_lang"),
                    job.get("text_block_count"),
                    job.get("inpaint_model"),
                    job.get("font_family"),
                    job.get("error"),
                    job["created_at"],
                    job["updated_at"],
                ),
            )
            self._conn.commit()

    def list_job_history(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM job_history ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    def delete_job_history(self, job_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM job_history WHERE job_id = ?", (job_id,))
            self._conn.commit()

    def upsert_batch_history(self, batch: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO batch_history (
                    batch_id, status, total_pages, completed_pages, failed_pages,
                    fail_fast, output_format, error, pages_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(batch_id) DO UPDATE SET
                    status = excluded.status,
                    completed_pages = excluded.completed_pages,
                    failed_pages = excluded.failed_pages,
                    error = excluded.error,
                    pages_json = excluded.pages_json,
                    updated_at = excluded.updated_at
                """,
                (
                    batch["batch_id"],
                    batch["status"],
                    int(batch["total_pages"]),
                    int(batch["completed_pages"]),
                    int(batch["failed_pages"]),
                    1 if batch.get("fail_fast") else 0,
                    batch.get("output_format", "zip"),
                    batch.get("error"),
                    json.dumps(batch.get("pages", []), ensure_ascii=False),
                    batch["created_at"],
                    batch["updated_at"],
                ),
            )
            self._conn.commit()

    def list_batch_history(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM batch_history ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
            out = []
            for r in rows:
                item = dict(r)
                item["fail_fast"] = bool(item["fail_fast"])
                item["pages"] = json.loads(item.pop("pages_json", "[]"))
                out.append(item)
            return out

    def delete_batch_history(self, batch_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM batch_history WHERE batch_id = ?", (batch_id,))
            self._conn.commit()

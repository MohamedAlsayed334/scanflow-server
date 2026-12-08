from __future__ import annotations

from dataclasses import dataclass
import threading

from scanflow.batches import BatchManager
from scanflow.config import Config
from scanflow.jobs import JobManager
from scanflow.pipeline.translation_pipeline import TranslationPipeline
from scanflow.storage import Storage
from scanflow.workflows import WorkflowManager


@dataclass
class Runtime:
    settings: Config
    storage: Storage
    pipeline: TranslationPipeline
    jobs: JobManager
    batches: BatchManager
    workflows: WorkflowManager
    pipeline_lock: threading.Lock
    admin_session_cookie: str = "scanflow_admin_session"

    @property
    def api_token_expected(self) -> str | None:
        return self.settings.api_token

    @property
    def admin_password_expected(self) -> str | None:
        return self.settings.admin_password

    @property
    def api_token_required(self) -> bool:
        return bool(self.api_token_expected) or self.storage.has_api_tokens()

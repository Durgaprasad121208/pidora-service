"""ExportJob, ExportResult."""
from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from uuid import uuid4

from pydantic import BaseModel, Field

__all__ = ["ExportTarget", "JobStatus", "ExportJob", "ExportResult"]


class ExportTarget(str, Enum):
    wincc_unified = "wincc_unified"
    wincc_pdl = "wincc_pdl"
    movicon11 = "movicon11"
    movicon_next = "movicon_next"


class JobStatus(str, Enum):
    pending = "pending"
    running = "running"
    done = "done"
    failed = "failed"


class ExportJob(BaseModel):
    id: str = Field(default_factory=lambda: uuid4().hex[:12])
    screen_id: str
    screen_version: int
    target: ExportTarget
    target_version: str | None = None  # e.g. "V19", "7.5"
    status: JobStatus = JobStatus.pending
    requested_by: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ExportResult(BaseModel):
    job_id: str
    files: list[str] = []
    warnings: list[str] = []
    errors: list[str] = []

    @property
    def ok(self) -> bool:
        return not self.errors

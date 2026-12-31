"""In-memory records and errors of the job service."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from app.algorithm.automatic import AutomaticPage
from app.algorithm.uploads import UploadedSource
from app.schemas import JobStatus


@dataclass(frozen=True, slots=True)
class UploadPayload:
    """Hold one validated browser filename and its immutable payload."""

    name: str
    data: bytes


@dataclass(frozen=True, slots=True)
class ProcessedDocument:
    """Hold one successful recording and all digitized pages in memory."""

    source_name: str
    pages: tuple[AutomaticPage, ...]
    ignored_pages: tuple[str, ...]
    processed_at: str
    source: UploadedSource | None = None


@dataclass(slots=True)
class JobRecord:
    """Store mutable processing state behind the registry lock."""

    id: str
    client_id: str
    status: JobStatus
    progress: float
    stage: str
    created_at: str
    updated_at: str
    recordings: tuple[UploadPayload, ...]
    references: tuple[UploadPayload, ...]
    documents: tuple[ProcessedDocument, ...] = ()
    errors: tuple[str, ...] = ()
    size_bytes: int = 0  # uploaded bytes held for this job
    last_used: float = 0.0  # registry clock; expiry counts from here
    address: str = ""  # submitter, for the per-address cap; never logged or returned


@dataclass(frozen=True, slots=True)
class DownloadPayload:
    """Hold one API-ready download and its content metadata."""

    data: bytes
    filename: str
    media_type: str


class JobNotFoundError(KeyError):
    """Indicate that a job is absent or belongs to another browser session."""


class ServerBusyError(RuntimeError):
    """Indicate that the server-wide limits leave no room for another job."""


class JobNotReadyError(RuntimeError):
    """Indicate that result access was requested before processing completed."""


def utc_now() -> str:
    """Return one sortable ISO-8601 UTC timestamp."""

    return datetime.now(UTC).isoformat(timespec="seconds")

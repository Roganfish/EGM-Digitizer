"""Submit, list, read, and delete processing jobs."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from fastapi.responses import Response

from app.api.deps import client_address, client_id_header, get_registry, read_upload
from app.api.errors import http_error
from app.core.config import MAX_BATCH_BYTES, MAX_BATCH_FILES
from app.schemas import JobListResponse, JobSummary
from app.services.records import JobNotFoundError, JobNotReadyError, ServerBusyError
from app.services.registry import JobRegistry

router = APIRouter()


@router.post(
    "/jobs",
    response_model=JobSummary,
    status_code=status.HTTP_202_ACCEPTED,
    tags=["jobs"],
)
async def submit_job(
    recordings: Annotated[list[UploadFile], File()],
    references: Annotated[list[UploadFile] | None, File()] = None,
    client_id: str = Depends(client_id_header),
    job_registry: JobRegistry = Depends(get_registry),
    address: str = Depends(client_address),
) -> JobSummary:
    """Accept one explicit EGM batch and enqueue deterministic processing."""

    upload_count = len(recordings) + len(references or [])
    if upload_count > MAX_BATCH_FILES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "batch_too_large", "message": f"A batch is limited to {MAX_BATCH_FILES} files."},
        )
    recording_payloads = tuple([await read_upload(upload) for upload in recordings])
    reference_payloads = tuple(
        [await read_upload(upload) for upload in (references or [])]
    )
    total_bytes = sum(len(upload.data) for upload in (*recording_payloads, *reference_payloads))
    if total_bytes > MAX_BATCH_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail={"code": "batch_too_large", "message": "The combined batch is limited to 250 MB."},
        )
    try:
        return job_registry.submit(client_id, recording_payloads, reference_payloads, address)
    except (ValueError, ServerBusyError) as error:
        raise http_error(error) from error


@router.get("/jobs", response_model=JobListResponse, tags=["jobs"])
def list_jobs(client_id: str = Depends(client_id_header), job_registry: JobRegistry = Depends(get_registry)) -> JobListResponse:
    """Return session-local job history without exposing uploaded bytes."""

    return job_registry.list(client_id)


@router.get("/jobs/{job_id}", response_model=JobSummary, tags=["jobs"])
def get_job(job_id: str, client_id: str = Depends(client_id_header), job_registry: JobRegistry = Depends(get_registry)) -> JobSummary:
    """Return the latest processing state and result summaries for one job."""

    try:
        return job_registry.get(client_id, job_id)
    except JobNotFoundError as error:
        raise http_error(error) from error


@router.delete(
    "/jobs/{job_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["jobs"],
)
def delete_job(job_id: str, client_id: str = Depends(client_id_header), job_registry: JobRegistry = Depends(get_registry)) -> Response:
    """Delete one finished session-local job and release its in-memory data."""

    try:
        job_registry.delete(client_id, job_id)
    except (JobNotFoundError, JobNotReadyError) as error:
        raise http_error(error) from error
    return Response(status_code=status.HTTP_204_NO_CONTENT)

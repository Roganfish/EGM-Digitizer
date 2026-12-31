"""CSV, MATLAB, and WFDB downloads."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response

from app.api.deps import client_id_header, get_registry
from app.api.errors import http_error
from app.services.records import DownloadPayload, JobNotFoundError, JobNotReadyError
from app.services.registry import JobRegistry

router = APIRouter()


def parse_formats(value: str) -> frozenset[str]:
    """Parse a comma-separated export-format query into normalized names."""

    return frozenset(part.strip().casefold() for part in value.split(",") if part.strip())


def download_response(payload: DownloadPayload) -> Response:
    """Build a browser download response with a safe RFC-compatible filename."""

    filename = payload.filename.replace('"', "_").replace("\r", "_").replace("\n", "_")
    return Response(
        content=payload.data,
        media_type=payload.media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/jobs/{job_id}/exports/batch", tags=["exports"])
def export_batch(
    job_id: str,
    fs: Annotated[int, Query(ge=1, le=20_000)] = 500,
    formats: Annotated[str, Query()] = "csv,mat,wfdb",
    sweep: Annotated[float, Query(ge=1.0, le=1_000.0)] = 25.0,
    client_id: str = Depends(client_id_header),
    job_registry: JobRegistry = Depends(get_registry),
) -> Response:
    """Download selected formats for every successful page in one job."""

    try:
        payload = job_registry.batch_export(
            client_id,
            job_id,
            sampling_rate=fs,
            formats=parse_formats(formats),
            sweep_speed_mm_s=sweep,
        )
    except (JobNotFoundError, JobNotReadyError, ValueError) as error:
        raise http_error(error) from error
    return download_response(payload)


@router.get(
    "/jobs/{job_id}/documents/{document_index}/pages/{page_index}/exports",
    tags=["exports"],
)
def export_recording_or_lead(
    job_id: str,
    document_index: int,
    page_index: int,
    lead: Annotated[int | None, Query(ge=0)] = None,
    fs: Annotated[int, Query(ge=1, le=20_000)] = 500,
    formats: Annotated[str, Query()] = "csv,mat,wfdb",
    sweep: Annotated[float, Query(ge=1.0, le=1_000.0)] = 25.0,
    client_id: str = Depends(client_id_header),
    job_registry: JobRegistry = Depends(get_registry),
) -> Response:
    """Download all page leads or one explicitly selected lead."""

    try:
        if lead is None:
            payload = job_registry.recording_export(
                client_id,
                job_id,
                document_index,
                page_index,
                sampling_rate=fs,
                formats=parse_formats(formats),
                sweep_speed_mm_s=sweep,
            )
        else:
            payload = job_registry.lead_export(
                client_id,
                job_id,
                document_index,
                page_index,
                lead_index=lead,
                sampling_rate=fs,
                formats=parse_formats(formats),
                sweep_speed_mm_s=sweep,
            )
    except (JobNotFoundError, JobNotReadyError, ValueError, IndexError) as error:
        raise http_error(error) from error
    return download_response(payload)

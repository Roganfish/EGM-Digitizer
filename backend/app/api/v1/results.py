"""Reconstructed signals and source overlays."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response

from app.api.deps import client_id_header, get_registry
from app.api.errors import http_error
from app.schemas import SignalResponse
from app.services.records import JobNotFoundError, JobNotReadyError
from app.services.registry import JobRegistry

router = APIRouter()


@router.get(
    "/jobs/{job_id}/documents/{document_index}/pages/{page_index}/signals",
    response_model=SignalResponse,
    tags=["results"],
)
def get_signals(
    job_id: str,
    document_index: int,
    page_index: int,
    lead: Annotated[int | None, Query(ge=0)] = None,
    max_points: Annotated[int, Query(ge=500, le=20_000)] = 6000,
    sweep: Annotated[float, Query(ge=1.0, le=1_000.0)] = 25.0,
    client_id: str = Depends(client_id_header),
    job_registry: JobRegistry = Depends(get_registry),
) -> SignalResponse:
    """Return Canvas-ready waveform samples for all leads or one selected lead."""

    try:
        return job_registry.signals(
            client_id,
            job_id,
            document_index,
            page_index,
            lead_index=lead,
            max_points=max_points,
            sweep_speed_mm_s=sweep,
        )
    except (JobNotFoundError, JobNotReadyError, ValueError, IndexError) as error:
        raise http_error(error) from error


@router.get(
    "/jobs/{job_id}/documents/{document_index}/pages/{page_index}/source-overlay.png",
    tags=["results"],
)
def get_source_overlay(
    job_id: str,
    document_index: int,
    page_index: int,
    client_id: str = Depends(client_id_header),
    job_registry: JobRegistry = Depends(get_registry),
) -> Response:
    """Return the uploaded page with extracted trace centerlines overlaid."""

    try:
        data = job_registry.source_overlay(client_id, job_id, document_index, page_index)
    except (JobNotFoundError, JobNotReadyError, IndexError) as error:
        raise http_error(error) from error
    return Response(content=data, media_type="image/png")

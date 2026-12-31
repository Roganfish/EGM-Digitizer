"""Readiness check."""

from __future__ import annotations

from fastapi import APIRouter

from app.algorithm.config import PIPELINE_VERSION
from app.schemas import HealthResponse

router = APIRouter()


@router.get("/health", response_model=HealthResponse, tags=["system"])
def health() -> HealthResponse:
    """Report service readiness without initializing OCR models."""

    return HealthResponse(
        service="intracardiac-egm-digitizer",
        pipeline_version=PIPELINE_VERSION,
    )

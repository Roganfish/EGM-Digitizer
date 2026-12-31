"""Error and health responses shared by every route."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class ApiError(BaseModel):
    """Describe one stable machine-readable API error response."""

    code: str
    message: str


class ErrorResponse(BaseModel):
    """Wrap one error using FastAPI's standard detail envelope."""

    detail: ApiError


class HealthResponse(BaseModel):
    """Report API readiness and the deterministic pipeline version."""

    status: Literal["ok"] = "ok"
    service: str
    pipeline_version: str

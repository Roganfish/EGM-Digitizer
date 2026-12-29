"""Typed public API schemas for the research digitization service."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


# Step 1. Define the states a job can report to the browser.
JobStatus = Literal["queued", "processing", "completed", "completed_with_errors", "failed"]


# Step 2. Use a consistent response format for errors and health checks.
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


# Step 3. Group lead measurements by page and recording.
class LeadSummary(BaseModel):
    """Expose the scientific measurements for one reconstructed lead."""

    index: int
    name: str
    samples: int
    duration_s: float
    calibration_mv: float | None
    pulse_height_px: float | None
    mv_per_grid: float | None


class PageSummary(BaseModel):
    """Describe one detected waveform page and its ordered leads."""

    index: int
    page_number: int
    layout_id: str
    amplitude_unit: str
    amplitude_calibrated: bool
    has_reference: bool
    source_width_px: int
    source_height_px: int
    grid_spacing_x_px: float
    grid_spacing_y_px: float
    output_fs_hz: int
    warning: str | None
    leads: list[LeadSummary]
    part_number: int | None = None
    part_count: int = 1


class DocumentSummary(BaseModel):
    """Describe one uploaded recording and every usable EGM page it produced."""

    index: int
    source_name: str
    processed_at: str
    ignored_pages: list[str]
    pages: list[PageSummary]


# Step 4. Report progress and results for each job in the current session.
class JobSummary(BaseModel):
    """Return the complete observable state of one processing job."""

    id: str
    status: JobStatus
    progress: float = Field(ge=0.0, le=1.0)
    stage: str
    created_at: str
    updated_at: str
    recording_count: int
    reference_count: int
    documents: list[DocumentSummary]
    errors: list[str]


class JobListResponse(BaseModel):
    """Return newest-first processing history for one browser session."""

    jobs: list[JobSummary]


# Step 5. Send time and amplitude samples for the selected leads.
class SignalSeries(BaseModel):
    """Return one display-optimized lead waveform without altering exports."""

    index: int
    name: str
    unit: str
    fs_hz: int
    original_samples: int
    displayed_samples: int
    time_s: list[float]
    amplitude: list[float]


class SignalResponse(BaseModel):
    """Return one page's selected display waveforms and timing contract."""

    source_name: str
    page_number: int
    seconds_per_grid: float
    series: list[SignalSeries]

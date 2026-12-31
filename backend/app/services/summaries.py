"""Convert internal records into public API summaries."""

from __future__ import annotations

from app.algorithm.automatic import AutomaticPage
from app.schemas import DocumentSummary, JobSummary, LeadSummary, PageSummary

from .records import JobRecord, ProcessedDocument


def lead_summary(page: AutomaticPage, position: int) -> LeadSummary:
    """Serialize one lead and its optional reference calibration measurements."""

    lead = page.result.leads[position]
    reference_lead = (
        page.reference.leads[position]
        if page.reference is not None and position < len(page.reference.leads)
        else None
    )
    return LeadSummary(
        index=position,
        name=lead.name,
        samples=int(lead.amplitude_grid.size),
        duration_s=round(float(lead.time_s[-1]), 6),
        calibration_mv=(reference_lead.calibration_mv if reference_lead else None),
        pulse_height_px=(reference_lead.pulse_height_px if reference_lead else None),
        mv_per_grid=(reference_lead.mv_per_grid if reference_lead else None),
    )


def page_summary(page: AutomaticPage, position: int) -> PageSummary:
    """Serialize one digitized page without transmitting full waveform arrays."""

    result = page.result
    return PageSummary(
        index=position,
        page_number=page.page_number,
        layout_id=result.layout_id,
        amplitude_unit=result.amplitude_unit,
        amplitude_calibrated=result.amplitude_calibrated,
        has_reference=page.reference is not None,
        source_width_px=result.image_width,
        source_height_px=result.image_height,
        grid_spacing_x_px=result.grid_spacing_x_px,
        grid_spacing_y_px=result.grid_spacing_y_px,
        output_fs_hz=result.output_fs_hz,
        warning=page.warning,
        part_number=page.part_number,
        part_count=page.part_count,
        leads=[lead_summary(page, lead_index) for lead_index in range(len(result.leads))],
    )


def document_summary(document: ProcessedDocument, position: int) -> DocumentSummary:
    """Serialize one completed uploaded recording for the public API."""

    return DocumentSummary(
        index=position,
        source_name=document.source_name,
        processed_at=document.processed_at,
        ignored_pages=list(document.ignored_pages),
        pages=[page_summary(page, index) for index, page in enumerate(document.pages)],
    )


def job_summary(job: JobRecord) -> JobSummary:
    """Create a detached public snapshot from one mutable internal job record."""

    return JobSummary(
        id=job.id,
        status=job.status,
        progress=job.progress,
        stage=job.stage,
        created_at=job.created_at,
        updated_at=job.updated_at,
        recording_count=len(job.recordings),
        reference_count=len(job.references),
        documents=[
            document_summary(document, index)
            for index, document in enumerate(job.documents)
        ],
        errors=list(job.errors),
    )

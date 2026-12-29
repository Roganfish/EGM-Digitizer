"""Thread-safe in-memory application service around the validated EGM pipeline."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from io import BytesIO
from math import ceil, isfinite
from pathlib import Path
from threading import RLock
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np
from PIL import Image, ImageDraw

from algorithm.automatic import AutomaticPage, analyze_document, analyze_reference_upload, attach_reference, recording_parts
from algorithm.config import PIPELINE_VERSION
from algorithm.exporters import export_result_bytes, resample_result, select_result_lead
from algorithm.models import DigitizationResult
from algorithm.reference import ReferenceAnalysis, ReferenceOCR
from algorithm.uploads import UploadedSource, build_uploaded_sources, load_uploaded_image

from .schemas import (
    DocumentSummary,
    JobListResponse,
    JobStatus,
    JobSummary,
    LeadSummary,
    PageSummary,
    SignalResponse,
    SignalSeries,
)


SUPPORTED_FORMATS = frozenset({"csv", "mat", "wfdb"})
MIN_SAMPLING_RATE_HZ = 1
MAX_SAMPLING_RATE_HZ = 20_000
MIN_SWEEP_SPEED_MM_S = 1.0
MAX_SWEEP_SPEED_MM_S = 1_000.0
TRACE_COLORS = ("#0891b2", "#4f46e5", "#0f9f6e", "#d97706")
MAX_JOBS_PER_CLIENT = 20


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


@dataclass(frozen=True, slots=True)
class DownloadPayload:
    """Hold one API-ready download and its content metadata."""

    data: bytes
    filename: str
    media_type: str


class JobNotFoundError(KeyError):
    """Indicate that a job is absent or belongs to another browser session."""


class JobNotReadyError(RuntimeError):
    """Indicate that result access was requested before processing completed."""


def _utc_now() -> str:
    """Return one sortable ISO-8601 UTC timestamp."""

    return datetime.now(UTC).isoformat(timespec="seconds")


def _deduplicate_uploads(uploads: tuple[UploadPayload, ...]) -> tuple[UploadPayload, ...]:
    """Silently replace same-name uploads while preserving their first position."""

    selected: list[UploadPayload] = []
    positions: dict[str, int] = {}
    for upload in uploads:
        identity = upload.name.casefold()
        if identity in positions:
            selected[positions[identity]] = upload
        else:
            positions[identity] = len(selected)
            selected.append(upload)
    return tuple(selected)


def _source(upload: UploadPayload) -> UploadedSource:
    """Adapt one upload to the existing deterministic in-memory source type."""

    sources = build_uploaded_sources(((upload.name, upload.data),))
    if len(sources) != 1:
        raise ValueError("Exactly one uploaded source was expected.")
    return sources[0]


def _release_source_image(page: AutomaticPage) -> AutomaticPage:
    """Retain page results while releasing the decoded source image from job memory."""

    return replace(page, image=Image.new("L", (1, 1), 255))


def _reject_reference_source_conflict(
    source_name: str,
    detected_reference: ReferenceAnalysis | None,
    shared_reference: UploadPayload | None,
) -> None:
    """Reject a recording that supplies an embedded and an uploaded shared reference."""

    if detected_reference is None or shared_reference is None:
        return
    raise ValueError(
        "Reference conflict: the recording contains an embedded reference, while "
        f"'{shared_reference.name}' was also uploaded as a shared reference. Use either "
        f"the reference inside '{source_name}' or one shared reference, not both."
    )


def _seconds_per_grid(sweep_speed_mm_s: float) -> float:
    """Convert a 1 mm small-grid sweep speed into seconds per small grid."""

    if not isfinite(sweep_speed_mm_s) or not (
        MIN_SWEEP_SPEED_MM_S <= sweep_speed_mm_s <= MAX_SWEEP_SPEED_MM_S
    ):
        raise ValueError("Sweep speed must be between 1 and 1000 mm/s.")
    return 1.0 / sweep_speed_mm_s


def _lead_summary(page: AutomaticPage, position: int) -> LeadSummary:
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


def _page_summary(page: AutomaticPage, position: int) -> PageSummary:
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
        leads=[_lead_summary(page, lead_index) for lead_index in range(len(result.leads))],
    )


def _document_summary(document: ProcessedDocument, position: int) -> DocumentSummary:
    """Serialize one completed uploaded recording for the public API."""

    return DocumentSummary(
        index=position,
        source_name=document.source_name,
        processed_at=document.processed_at,
        ignored_pages=list(document.ignored_pages),
        pages=[_page_summary(page, index) for index, page in enumerate(document.pages)],
    )


def _job_summary(job: JobRecord) -> JobSummary:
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
            _document_summary(document, index)
            for index, document in enumerate(job.documents)
        ],
        errors=list(job.errors),
    )


def _export_stem(source_name: str, page: AutomaticPage, page_count: int) -> str:
    """Create a stable page-aware export stem for the Web API."""

    stem = Path(source_name).stem
    if page_count > 1:
        stem = f"{stem}_page{page.page_number:03d}"
    return f"{stem}_part{page.part_number:02d}" if page.part_number is not None else stem


def _serialized_files(
    result: DigitizationResult,
    stem: str,
    formats: frozenset[str],
) -> tuple[tuple[str, bytes], ...]:
    """Serialize one result into only the requested research formats."""

    bundle = export_result_bytes(result, include_mat="mat" in formats, stem=stem)
    files: list[tuple[str, bytes]] = []
    if "csv" in formats:
        files.append((bundle.csv_filename, bundle.csv_bytes))
    if "mat" in formats and bundle.mat_filename and bundle.mat_bytes is not None:
        files.append((bundle.mat_filename, bundle.mat_bytes))
    if "wfdb" in formats:
        files.extend(
            (
                (bundle.wfdb_header_filename, bundle.wfdb_header_bytes),
                (bundle.wfdb_data_filename, bundle.wfdb_data_bytes),
            )
        )
    return tuple(files)


def _package_download(
    files: tuple[tuple[str, bytes], ...],
    package_name: str,
) -> DownloadPayload:
    """Return one direct file or a ZIP package for a multi-file export."""

    if len(files) == 1:
        filename, data = files[0]
        media_type = "text/csv" if filename.endswith(".csv") else "application/octet-stream"
        return DownloadPayload(data=data, filename=filename, media_type=media_type)
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        for filename, data in files:
            archive.writestr(filename, data)
    return DownloadPayload(
        data=buffer.getvalue(),
        filename=f"{package_name}.zip",
        media_type="application/zip",
    )


class JobRegistry:
    """Own background processing jobs and enforce browser-session isolation."""

    def __init__(self, *, workers: int = 2) -> None:
        """Initialize the bounded executor, OCR lock, and in-memory registry."""

        self._jobs: dict[str, JobRecord] = {}
        self._lock = RLock()
        self._ocr_lock = RLock()
        self._ocr: ReferenceOCR | None = None
        self._executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="egm-job")

    def close(self) -> None:
        """Stop accepting work and wait for submitted processing jobs to finish."""

        self._executor.shutdown(wait=True, cancel_futures=False)

    def submit(
        self,
        client_id: str,
        recordings: tuple[UploadPayload, ...],
        references: tuple[UploadPayload, ...],
    ) -> JobSummary:
        """Validate, enqueue, and return one new filename-deduplicated job."""

        recordings = _deduplicate_uploads(recordings)
        references = _deduplicate_uploads(references)
        if not recordings:
            raise ValueError("Select at least one EGM PNG or PDF before processing.")
        if len(references) > 1:
            raise ValueError("Select only one shared reference per batch.")
        now = _utc_now()
        job = JobRecord(
            id=uuid4().hex,
            client_id=client_id,
            status="queued",
            progress=0.0,
            stage="Queued",
            created_at=now,
            updated_at=now,
            recordings=recordings,
            references=references,
        )
        with self._lock:
            self._jobs[job.id] = job
            self._trim_client_jobs(client_id)
            snapshot = _job_summary(job)
        self._executor.submit(self._process, job.id)
        return snapshot

    def get(self, client_id: str, job_id: str) -> JobSummary:
        """Return one session-owned job snapshot or raise a privacy-preserving miss."""

        with self._lock:
            return _job_summary(self._owned_job(client_id, job_id))

    def list(self, client_id: str) -> JobListResponse:
        """Return newest-first job history belonging to one browser session."""

        with self._lock:
            jobs = [job for job in self._jobs.values() if job.client_id == client_id]
            jobs.sort(key=lambda item: item.created_at, reverse=True)
            return JobListResponse(jobs=[_job_summary(job) for job in jobs])

    def delete(self, client_id: str, job_id: str) -> None:
        """Remove one completed or failed job and release its in-memory source data."""

        with self._lock:
            job = self._owned_job(client_id, job_id)
            if job.status in {"queued", "processing"}:
                raise JobNotReadyError("A running job cannot be deleted.")
            del self._jobs[job_id]

    def signals(
        self,
        client_id: str,
        job_id: str,
        document_index: int,
        page_index: int,
        *,
        lead_index: int | None,
        max_points: int,
        sweep_speed_mm_s: float = 25.0,
    ) -> SignalResponse:
        """Return display samples retimed to the selected sweep speed."""

        page, source_name, _page_count = self._result_page(
            client_id, job_id, document_index, page_index
        )
        seconds_per_grid = _seconds_per_grid(sweep_speed_mm_s)
        display_result = resample_result(
            page.result,
            page.result.output_fs_hz,
            seconds_per_grid,
        )
        positions = (
            (lead_index,)
            if lead_index is not None
            else tuple(range(len(display_result.leads)))
        )
        if any(position is None or not 0 <= position < len(display_result.leads) for position in positions):
            raise IndexError("The selected lead is outside the detected lead range.")
        series = [
            self._signal_series(display_result, int(position), max_points)
            for position in positions
        ]
        return SignalResponse(
            source_name=source_name,
            page_number=page.page_number,
            seconds_per_grid=seconds_per_grid,
            series=series,
        )

    def source_overlay(
        self,
        client_id: str,
        job_id: str,
        document_index: int,
        page_index: int,
    ) -> bytes:
        """Render the detected ROI and extracted lead centerlines over the source page."""

        page, document = self._result_document_page(
            client_id, job_id, document_index, page_index
        )
        source_image = (
            load_uploaded_image(document.source, page_number=page.page_number, mode="RGB")
            if document.source is not None
            else page.image
        )
        overlay = source_image.convert("RGB").copy()
        draw = ImageDraw.Draw(overlay)
        line_width = max(2, overlay.width // 2000)
        is_pdf = Path(document.source_name).suffix.casefold() == ".pdf"
        for position, (lead, color) in enumerate(
            zip(page.result.leads, TRACE_COLORS, strict=False),
            start=1,
        ):
            points = list(zip(lead.trace.columns_px.tolist(), lead.trace.rows_px.tolist()))
            stops = (*lead.trace.panel_starts[1:], len(points))
            for start, stop in zip(lead.trace.panel_starts, stops, strict=True):
                if stop - start > 1:
                    draw.line(points[start:stop], fill=color, width=line_width)
            label_left = int(lead.trace.columns_px[0]) if is_pdf else page.result.roi_box[0]
            label_x = max(4, label_left + 6)
            label_y = max(4, min(overlay.height - 17, page.result.lead_band_centers_px[position - 1] - 8))
            draw.rounded_rectangle(
                (label_x, label_y, label_x + 25, label_y + 15),
                radius=3,
                fill=color,
            )
            draw.text((label_x + 5, label_y + 2), f"L{position}", fill="white")
        boxes = page.result.panel_rois or (page.result.roi_box,)
        if is_pdf:
            boxes = tuple((min(lefts), top, right, bottom) for lefts, (_, top, right, bottom)
                          in zip(page.result.trace_panel_lefts(), boxes, strict=True))
        for roi_box in boxes:
            draw.rectangle(roi_box, outline="#155eef", width=line_width)
        buffer = BytesIO()
        overlay.save(buffer, format="PNG", optimize=True)
        return buffer.getvalue()

    def batch_export(
        self,
        client_id: str,
        job_id: str,
        *,
        sampling_rate: int,
        formats: frozenset[str],
        sweep_speed_mm_s: float = 25.0,
    ) -> DownloadPayload:
        """Package every detected page in one job using selected output settings."""

        seconds_per_grid = self._validate_export_settings(
            sampling_rate,
            formats,
            sweep_speed_mm_s,
        )
        with self._lock:
            job = self._owned_ready_job(client_id, job_id)
            documents = job.documents
        page_total = sum(len(document.pages) for document in documents)
        if page_total == 1:
            document = documents[0]
            page = document.pages[0]
            stem = _export_stem(document.source_name, page, len(document.pages))
            result = resample_result(page.result, sampling_rate, seconds_per_grid)
            return _package_download(
                _serialized_files(result, stem, formats),
                "egm_batch_exports",
            )

        buffer = BytesIO()
        page_position = 0
        with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
            for document in documents:
                for page in document.pages:
                    page_position += 1
                    stem = _export_stem(
                        document.source_name,
                        page,
                        len(document.pages),
                    )
                    result = resample_result(page.result, sampling_rate, seconds_per_grid)
                    prefix = f"{page_position:03d}_{Path(stem).name}/"
                    for filename, data in _serialized_files(result, stem, formats):
                        archive.writestr(f"{prefix}{filename}", data)
        return DownloadPayload(
            data=buffer.getvalue(),
            filename="egm_batch_exports.zip",
            media_type="application/zip",
        )

    def lead_export(
        self,
        client_id: str,
        job_id: str,
        document_index: int,
        page_index: int,
        *,
        lead_index: int,
        sampling_rate: int,
        formats: frozenset[str],
        sweep_speed_mm_s: float = 25.0,
    ) -> DownloadPayload:
        """Package the selected formats for exactly one reconstructed lead."""

        seconds_per_grid = self._validate_export_settings(
            sampling_rate,
            formats,
            sweep_speed_mm_s,
        )
        page, source_name, page_count = self._result_page(
            client_id, job_id, document_index, page_index
        )
        selected = select_result_lead(page.result, lead_index)
        result = resample_result(selected, sampling_rate, seconds_per_grid)
        stem = f"{_export_stem(source_name, page, page_count)}_lead{lead_index + 1:02d}"
        return _package_download(
            _serialized_files(result, stem, formats),
            stem,
        )

    def recording_export(
        self,
        client_id: str,
        job_id: str,
        document_index: int,
        page_index: int,
        *,
        sampling_rate: int,
        formats: frozenset[str],
        sweep_speed_mm_s: float = 25.0,
    ) -> DownloadPayload:
        """Package every reconstructed lead from the selected recording page."""

        seconds_per_grid = self._validate_export_settings(
            sampling_rate,
            formats,
            sweep_speed_mm_s,
        )
        page, source_name, page_count = self._result_page(
            client_id, job_id, document_index, page_index
        )
        result = resample_result(page.result, sampling_rate, seconds_per_grid)
        stem = _export_stem(source_name, page, page_count)
        return _package_download(
            _serialized_files(result, stem, formats),
            stem,
        )

    def _trim_client_jobs(self, client_id: str) -> None:
        """Keep bounded session history without deleting queued or running work."""

        client_jobs = [job for job in self._jobs.values() if job.client_id == client_id]
        client_jobs.sort(key=lambda item: item.created_at, reverse=True)
        removable = [
            job for job in client_jobs[MAX_JOBS_PER_CLIENT:]
            if job.status not in {"queued", "processing"}
        ]
        for job in removable:
            self._jobs.pop(job.id, None)

    def _owned_job(self, client_id: str, job_id: str) -> JobRecord:
        """Resolve one job only when it belongs to the requesting browser session."""

        job = self._jobs.get(job_id)
        if job is None or job.client_id != client_id:
            raise JobNotFoundError(job_id)
        return job

    def _owned_ready_job(self, client_id: str, job_id: str) -> JobRecord:
        """Resolve one session-owned job whose successful results are available."""

        job = self._owned_job(client_id, job_id)
        if job.status not in {"completed", "completed_with_errors"} or not job.documents:
            raise JobNotReadyError("The requested job does not have completed results.")
        return job

    def _result_page(
        self,
        client_id: str,
        job_id: str,
        document_index: int,
        page_index: int,
    ) -> tuple[AutomaticPage, str, int]:
        """Resolve one ready page with its source name and document page count."""

        page, document = self._result_document_page(
            client_id,
            job_id,
            document_index,
            page_index,
        )
        return page, document.source_name, len(document.pages)

    def _result_document_page(
        self,
        client_id: str,
        job_id: str,
        document_index: int,
        page_index: int,
    ) -> tuple[AutomaticPage, ProcessedDocument]:
        """Resolve one ready page together with its retained compressed source."""

        if document_index < 0 or page_index < 0:
            raise IndexError("Recording and page indexes must be zero or greater.")
        with self._lock:
            job = self._owned_ready_job(client_id, job_id)
            try:
                document = job.documents[document_index]
                page = document.pages[page_index]
            except IndexError as error:
                raise IndexError("The selected recording page does not exist.") from error
            return page, document

    def _signal_series(
        self,
        result: DigitizationResult,
        lead_index: int,
        max_points: int,
    ) -> SignalSeries:
        """Downsample one lead for display using bucket extrema to retain sharp EGM events."""

        lead = result.leads[lead_index]
        time_s = lead.time_s
        amplitude = lead.amplitude_grid
        if amplitude.size > max_points:
            bucket_width = max(1, ceil(amplitude.size / max(1, max_points // 2)))
            indexes: list[int] = [0]
            for start in range(0, amplitude.size, bucket_width):
                stop = min(amplitude.size, start + bucket_width)
                bucket = amplitude[start:stop]
                indexes.extend((start + int(np.argmin(bucket)), start + int(np.argmax(bucket))))
            indexes.append(amplitude.size - 1)
            selected = np.asarray(sorted(set(indexes)), dtype=np.int64)
            time_s = time_s[selected]
            amplitude = amplitude[selected]
        return SignalSeries(
            index=lead_index,
            name=lead.name,
            unit=result.amplitude_unit,
            fs_hz=lead.fs_hz,
            original_samples=int(lead.amplitude_grid.size),
            displayed_samples=int(amplitude.size),
            time_s=time_s.astype(float).tolist(),
            amplitude=amplitude.astype(float).tolist(),
        )

    def _validate_export_settings(
        self,
        sampling_rate: int,
        formats: frozenset[str],
        sweep_speed_mm_s: float,
    ) -> float:
        """Validate output settings and return seconds per selected small grid."""

        if not MIN_SAMPLING_RATE_HZ <= sampling_rate <= MAX_SAMPLING_RATE_HZ:
            raise ValueError("Sampling rate must be between 1 and 20000 Hz.")
        if not formats:
            raise ValueError("Select at least one output format.")
        unsupported = formats - SUPPORTED_FORMATS
        if unsupported:
            raise ValueError(f"Unsupported output format: {sorted(unsupported)[0]}.")
        return _seconds_per_grid(sweep_speed_mm_s)

    def _update(
        self,
        job_id: str,
        *,
        status: JobStatus | None = None,
        progress: float | None = None,
        stage: str | None = None,
        documents: tuple[ProcessedDocument, ...] | None = None,
        errors: tuple[str, ...] | None = None,
    ) -> None:
        """Apply one atomic state update to a background job."""

        with self._lock:
            job = self._jobs[job_id]
            if status is not None:
                job.status = status
            if progress is not None:
                job.progress = min(1.0, max(0.0, progress))
            if stage is not None:
                job.stage = stage
            if documents is not None:
                job.documents = documents
            if errors is not None:
                job.errors = errors
            job.updated_at = _utc_now()

    def _ocr_engine(self) -> ReferenceOCR:
        """Lazily initialize the packaged OCR engine inside the protected worker path."""

        if self._ocr is None:
            self._ocr = ReferenceOCR()
        return self._ocr

    def _process(self, job_id: str) -> None:
        """Run reference OCR and deterministic digitization for one queued job."""

        # Step 1. Read the submitted recordings and optional reference under the registry lock.
        with self._lock:
            job = self._jobs[job_id]
            recordings = job.recordings
            reference_uploads = job.references
        self._update(job_id, status="processing", progress=0.02, stage="Reading inputs")
        documents: list[ProcessedDocument] = []
        errors: list[str] = []
        reference_cache: dict[tuple[str, int | None], ReferenceAnalysis] = {}
        try:
            # Step 2. Process recordings in upload order and report progress for each one.
            for position, upload in enumerate(recordings):
                fraction = position / len(recordings)
                self._update(
                    job_id,
                    progress=0.1 + 0.82 * fraction,
                    stage=f"Processing {upload.name}",
                )
                try:
                    # Step 3. Let only one job use the OCR engine at a time.
                    with self._ocr_lock:
                        analysis = analyze_document(_source(upload), self._ocr_engine())
                    if not analysis.pages:
                        raise ValueError("No supported EGM waveform region was detected.")
                    reference = None

                    # Step 4. Check for an embedded reference before using a separate upload.
                    reference_upload = reference_uploads[0] if reference_uploads else None
                    _reject_reference_source_conflict(
                        upload.name,
                        analysis.detected_reference,
                        reference_upload,
                    )
                    if reference_upload is not None:
                        lead_counts = {len(page.result.leads) for page in analysis.pages}
                        expected_count = next(iter(lead_counts)) if len(lead_counts) == 1 else None

                        # Step 5. Reuse the reference analysis only when the expected lead count matches.
                        cache_key = (reference_upload.name.casefold(), expected_count)
                        reference = reference_cache.get(cache_key)
                        if reference is None:
                            with self._ocr_lock:
                                reference = analyze_reference_upload(
                                    _source(reference_upload),
                                    self._ocr_engine(),
                                    expected_count=expected_count,
                                )
                            reference_cache[cache_key] = reference

                    # Step 6. Apply the shared calibration when available and keep separate recording parts.
                    pages = analysis.pages
                    if reference is not None:
                        pages = tuple(attach_reference(page, reference) for page in pages)
                    documents.append(
                        ProcessedDocument(
                            source_name=upload.name,
                            pages=tuple(_release_source_image(part) for page in pages for part in recording_parts(page)),
                            ignored_pages=analysis.ignored_pages,
                            processed_at=_utc_now(),
                            source=analysis.source,
                        )
                    )
                except (OSError, ValueError, RuntimeError, IndexError) as error:
                    errors.append(f"{upload.name}: {error}")

            # Step 7. Keep successful recordings even if others in the batch failed.
            if not documents:
                self._update(
                    job_id,
                    status="failed",
                    progress=1.0,
                    stage="Processing failed",
                    errors=tuple(errors) or ("No recording produced a usable EGM signal.",),
                )
                return
            status: JobStatus = "completed_with_errors" if errors else "completed"
            self._update(
                job_id,
                status=status,
                progress=1.0,
                stage="Completed with warnings" if errors else "Completed",
                documents=tuple(documents),
                errors=tuple(errors),
            )
        except (OSError, ValueError, RuntimeError, IndexError) as error:
            self._update(
                job_id,
                status="failed",
                progress=1.0,
                stage="Processing failed",
                errors=(str(error),),
            )


def pipeline_version() -> str:
    """Expose the deterministic pipeline version without importing web concerns."""

    return PIPELINE_VERSION

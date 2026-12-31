"""Thread-safe in-memory application service around the validated EGM pipeline."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from io import BytesIO
import logging
from pathlib import Path
from threading import RLock
import time
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from PIL import Image

from app.algorithm.automatic import AutomaticPage, analyze_document, analyze_reference_upload, attach_reference, recording_parts
from app.algorithm.exporters import resample_result, select_result_lead
from app.algorithm.reference import ReferenceAnalysis, ReferenceOCR
from app.algorithm.uploads import UploadedSource, build_uploaded_sources, uploaded_page_count
from app.core.config import (
    JOB_TTL_SECONDS,
    MAX_ACTIVE_JOBS,
    MAX_ACTIVE_JOBS_PER_ADDRESS,
    MAX_BATCH_PAGES,
    MAX_STORED_BYTES,
    MAX_STORED_JOBS,
)
from app.schemas import JobListResponse, JobStatus, JobSummary, SignalResponse

from .exports import check_export_size, export_stem, package_download, seconds_per_grid as to_seconds_per_grid, serialized_files, validate_export_settings
from .overlay import render_source_overlay
from .records import (
    DownloadPayload,
    JobNotFoundError,
    JobNotReadyError,
    JobRecord,
    ProcessedDocument,
    ServerBusyError,
    UploadPayload,
    utc_now,
)
from .signals import signal_series
from .summaries import job_summary


logger = logging.getLogger(__name__)

MAX_JOBS_PER_CLIENT = 20
ACTIVE_STATUSES = frozenset({"queued", "processing"})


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


def _page_total(uploads: tuple[UploadPayload, ...]) -> int:
    """Count pages before any are analyzed. An unreadable file counts once and is reported later."""

    total = 0
    for upload in uploads:
        try:
            total += uploaded_page_count(_source(upload))
        except Exception:
            total += 1
    return total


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


class JobRegistry:
    """Own background processing jobs and enforce browser-session isolation."""

    def __init__(
        self,
        *,
        workers: int = 2,
        ttl_seconds: float = JOB_TTL_SECONDS,
        max_active_jobs: int = MAX_ACTIVE_JOBS,
        max_active_per_address: int = MAX_ACTIVE_JOBS_PER_ADDRESS,
        max_stored_jobs: int = MAX_STORED_JOBS,
        max_stored_bytes: int = MAX_STORED_BYTES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Initialize the bounded executor, OCR lock, and in-memory registry."""

        self._ttl_seconds = ttl_seconds
        self._max_active_jobs = max_active_jobs
        self._max_active_per_address = max_active_per_address
        self._max_stored_jobs = max_stored_jobs
        self._max_stored_bytes = max_stored_bytes
        self._clock = clock
        self._jobs: dict[str, JobRecord] = {}
        self._lock = RLock()
        self._ocr_lock = RLock()
        self._export_lock = RLock()  # one large download at a time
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
        address: str = "",
    ) -> JobSummary:
        """Validate, enqueue, and return one new filename-deduplicated job."""

        recordings = _deduplicate_uploads(recordings)
        references = _deduplicate_uploads(references)
        if not recordings:
            raise ValueError("Select at least one EGM PNG or PDF before processing.")
        if len(references) > 1:
            raise ValueError("Select only one shared reference per batch.")
        now = utc_now()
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
            address=address,
            size_bytes=sum(len(upload.data) for upload in (*recordings, *references)),
        )
        with self._lock:
            self.purge_expired()
            self._require_room(job.size_bytes, address)
            job.last_used = self._clock()
            self._jobs[job.id] = job
            self._trim_client_jobs(client_id)
            self._evict_over_limits()
            snapshot = job_summary(job)
        self._executor.submit(self._process, job.id)
        return snapshot

    def get(self, client_id: str, job_id: str) -> JobSummary:
        """Return one session-owned job snapshot or raise a privacy-preserving miss."""

        with self._lock:
            return job_summary(self._owned_job(client_id, job_id))

    def list(self, client_id: str) -> JobListResponse:
        """Return newest-first job history belonging to one browser session."""

        with self._lock:
            self.purge_expired()
            jobs = [job for job in self._jobs.values() if job.client_id == client_id]
            jobs.sort(key=lambda item: item.created_at, reverse=True)
            return JobListResponse(jobs=[job_summary(job) for job in jobs])

    def delete(self, client_id: str, job_id: str) -> None:
        """Remove one completed or failed job and release its in-memory source data."""

        with self._lock:
            job = self._owned_job(client_id, job_id)
            if job.status in ACTIVE_STATUSES:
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
        seconds_per_grid = to_seconds_per_grid(sweep_speed_mm_s)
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
            signal_series(display_result, int(position), max_points)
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
        return render_source_overlay(page, document)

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

        seconds_per_grid = validate_export_settings(
            sampling_rate,
            formats,
            sweep_speed_mm_s,
        )
        with self._lock:
            job = self._owned_ready_job(client_id, job_id)
            documents = job.documents
        check_export_size(
            (page.result for document in documents for page in document.pages), sampling_rate, seconds_per_grid
        )
        with self._export_lock:
            return self._package_batch(documents, sampling_rate, seconds_per_grid, formats)

    def _package_batch(
        self,
        documents: tuple[ProcessedDocument, ...],
        sampling_rate: int,
        seconds_per_grid: float,
        formats: frozenset[str],
    ) -> DownloadPayload:
        """Serialize every page of a job into one download."""

        page_total = sum(len(document.pages) for document in documents)
        if page_total == 1:
            document = documents[0]
            page = document.pages[0]
            stem = export_stem(document.source_name, page, len(document.pages))
            result = resample_result(page.result, sampling_rate, seconds_per_grid)
            return package_download(
                serialized_files(result, stem, formats),
                "egm_batch_exports",
            )

        buffer = BytesIO()
        page_position = 0
        with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
            for document in documents:
                for page in document.pages:
                    page_position += 1
                    stem = export_stem(
                        document.source_name,
                        page,
                        len(document.pages),
                    )
                    result = resample_result(page.result, sampling_rate, seconds_per_grid)
                    prefix = f"{page_position:03d}_{Path(stem).name}/"
                    for filename, data in serialized_files(result, stem, formats):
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

        seconds_per_grid = validate_export_settings(
            sampling_rate,
            formats,
            sweep_speed_mm_s,
        )
        page, source_name, page_count = self._result_page(
            client_id, job_id, document_index, page_index
        )
        selected = select_result_lead(page.result, lead_index)
        check_export_size((selected,), sampling_rate, seconds_per_grid)
        stem = f"{export_stem(source_name, page, page_count)}_lead{lead_index + 1:02d}"
        with self._export_lock:
            result = resample_result(selected, sampling_rate, seconds_per_grid)
            return package_download(
                serialized_files(result, stem, formats),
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

        seconds_per_grid = validate_export_settings(
            sampling_rate,
            formats,
            sweep_speed_mm_s,
        )
        page, source_name, page_count = self._result_page(
            client_id, job_id, document_index, page_index
        )
        check_export_size((page.result,), sampling_rate, seconds_per_grid)
        stem = export_stem(source_name, page, page_count)
        with self._export_lock:
            result = resample_result(page.result, sampling_rate, seconds_per_grid)
            return package_download(
                serialized_files(result, stem, formats),
                stem,
            )

    def purge_expired(self) -> None:
        """Delete finished jobs that nobody has used within the time to live."""

        with self._lock:
            cutoff = self._clock() - self._ttl_seconds
            expired = [
                job_id for job_id, job in self._jobs.items()
                if job.status not in ACTIVE_STATUSES and job.last_used <= cutoff
            ]
            for job_id in expired:
                del self._jobs[job_id]

    def _require_room(self, size_bytes: int, address: str) -> None:
        """Refuse a submission that running work leaves no room for."""

        active = [job for job in self._jobs.values() if job.status in ACTIVE_STATUSES]
        if address and sum(job.address == address for job in active) >= self._max_active_per_address:
            raise ServerBusyError("Jobs from your network are still running. Wait for one to finish.")
        if (
            len(active) >= self._max_active_jobs
            or sum(job.size_bytes for job in active) + size_bytes > self._max_stored_bytes
        ):
            raise ServerBusyError("The server is busy. Try again in a few minutes.")

    def _evict_over_limits(self) -> None:
        """Delete the least recently used finished jobs until the server-wide caps hold."""

        total = sum(job.size_bytes for job in self._jobs.values())
        finished = sorted(
            (job for job in self._jobs.values() if job.status not in ACTIVE_STATUSES),
            key=lambda job: job.last_used,
        )
        for job in finished:
            if len(self._jobs) <= self._max_stored_jobs and total <= self._max_stored_bytes:
                return
            total -= job.size_bytes
            del self._jobs[job.id]

    def _trim_client_jobs(self, client_id: str) -> None:
        """Keep bounded session history without deleting queued or running work."""

        client_jobs = [job for job in self._jobs.values() if job.client_id == client_id]
        client_jobs.sort(key=lambda item: item.created_at, reverse=True)
        removable = [
            job for job in client_jobs[MAX_JOBS_PER_CLIENT:]
            if job.status not in ACTIVE_STATUSES
        ]
        for job in removable:
            self._jobs.pop(job.id, None)

    def _owned_job(self, client_id: str, job_id: str) -> JobRecord:
        """Resolve one job only when it belongs to the requesting browser session."""

        self.purge_expired()
        job = self._jobs.get(job_id)
        if job is None or job.client_id != client_id:
            raise JobNotFoundError(job_id)
        job.last_used = self._clock()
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
            job.updated_at = utc_now()
            job.last_used = self._clock()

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
            with self._ocr_lock:  # PyMuPDF is not safe to call from both workers at once
                page_total = _page_total(recordings)
            if page_total > MAX_BATCH_PAGES:
                raise ValueError(
                    f"This batch has {page_total} pages; the limit is {MAX_BATCH_PAGES}. Split it into smaller batches."
                )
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
                            processed_at=utc_now(),
                            source=analysis.source,
                        )
                    )
                except (OSError, ValueError, RuntimeError, IndexError) as error:
                    errors.append(f"{upload.name}: {error}")
                except Exception as error:
                    # Only the type is logged, because messages can quote file names.
                    logger.error("A recording failed with an unexpected %s.", type(error).__name__)
                    errors.append(f"{upload.name}: the file could not be processed.")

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
        except Exception as error:
            # A job must always finish: a stuck one would hold a server-wide slot for good.
            # Only the type is logged, because messages can quote file names.
            logger.error("A job failed with an unexpected %s.", type(error).__name__)
            self._update(
                job_id,
                status="failed",
                progress=1.0,
                stage="Processing failed",
                errors=("The files could not be processed.",),
            )

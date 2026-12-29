"""Versioned FastAPI entry point for the intracardiac EGM research application."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
import re
from typing import Annotated, AsyncIterator

from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

from .schemas import ErrorResponse, HealthResponse, JobListResponse, JobSummary, SignalResponse
from .service import (
    DownloadPayload,
    JobNotFoundError,
    JobNotReadyError,
    JobRegistry,
    UploadPayload,
    pipeline_version,
)


API_PREFIX = "/api/v1"
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_BATCH_BYTES = 250 * 1024 * 1024
MAX_BATCH_FILES = 64
CLIENT_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{8,128}$")


def _client_id(x_session_id: Annotated[str, Header()]) -> str:
    """Validate the anonymous browser-session identifier used for job isolation."""

    if not CLIENT_ID_PATTERN.fullmatch(x_session_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "invalid_session", "message": "X-Session-ID is invalid."},
        )
    return x_session_id


async def _read_upload(upload: UploadFile) -> UploadPayload:
    """Read and size-limit one multipart PNG or PDF upload."""

    suffix = Path(upload.filename or "").suffix.casefold()
    if suffix not in {".png", ".pdf"}:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail={"code": "unsupported_file", "message": "Only PNG and PDF files are supported."},
        )
    data = await upload.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail={"code": "file_too_large", "message": "Each upload is limited to 25 MB."},
        )
    valid_signature = (
        data.startswith(b"\x89PNG\r\n\x1a\n")
        if suffix == ".png"
        else b"%PDF-" in data[:1024]
    )
    if not valid_signature:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail={"code": "invalid_file", "message": f"{upload.filename} is not a valid {suffix[1:].upper()} file."},
        )
    return UploadPayload(name=upload.filename or "upload", data=data)


def _formats(value: str) -> frozenset[str]:
    """Parse a comma-separated export-format query into normalized names."""

    return frozenset(part.strip().casefold() for part in value.split(",") if part.strip())


def _download_response(payload: DownloadPayload) -> Response:
    """Build a browser download response with a safe RFC-compatible filename."""

    filename = payload.filename.replace('"', "_").replace("\r", "_").replace("\n", "_")
    return Response(
        content=payload.data,
        media_type=payload.media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _http_error(error: Exception) -> HTTPException:
    """Map application-layer failures to stable public HTTP errors."""

    if isinstance(error, JobNotFoundError):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "job_not_found", "message": "The requested job was not found."},
        )
    if isinstance(error, JobNotReadyError):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "job_not_ready", "message": str(error)},
        )
    if isinstance(error, IndexError):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "result_not_found", "message": str(error)},
        )
    return HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail={"code": "invalid_request", "message": str(error)},
    )


def create_app(registry: JobRegistry | None = None) -> FastAPI:
    """Construct the API with an injectable registry for deterministic testing."""

    # Step 1. Share one in-memory job registry across requests.
    job_registry = registry or JobRegistry()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        """Release background worker threads during an orderly server shutdown."""

        yield
        job_registry.close()

    # Step 2. Configure the API and allow the local development interface to call it.
    app = FastAPI(
        title="Intracardiac EGM Digitization API",
        version="1.0.0",
        description="Deterministic research software for digitizing supported intracardiac EGM reports.",
        lifespan=lifespan,
        responses={
            400: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
            409: {"model": ErrorResponse},
        },
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Content-Type", "X-Session-ID"],
    )

    # Step 3. Expose a readiness check that does not load the OCR models.
    @app.get(f"{API_PREFIX}/health", response_model=HealthResponse, tags=["system"])
    def health() -> HealthResponse:
        """Report service readiness without initializing OCR models."""

        return HealthResponse(
            service="intracardiac-egm-digitizer",
            pipeline_version=pipeline_version(),
        )

    # Step 4. Check upload limits before queuing a batch.
    @app.post(
        f"{API_PREFIX}/jobs",
        response_model=JobSummary,
        status_code=status.HTTP_202_ACCEPTED,
        tags=["jobs"],
    )
    async def submit_job(
        recordings: Annotated[list[UploadFile], File()],
        references: Annotated[list[UploadFile] | None, File()] = None,
        client_id: str = Depends(_client_id),
    ) -> JobSummary:
        """Accept one explicit EGM batch and enqueue deterministic processing."""

        upload_count = len(recordings) + len(references or [])
        if upload_count > MAX_BATCH_FILES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "batch_too_large", "message": f"A batch is limited to {MAX_BATCH_FILES} files."},
            )
        recording_payloads = tuple([await _read_upload(upload) for upload in recordings])
        reference_payloads = tuple(
            [await _read_upload(upload) for upload in (references or [])]
        )
        total_bytes = sum(len(upload.data) for upload in (*recording_payloads, *reference_payloads))
        if total_bytes > MAX_BATCH_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail={"code": "batch_too_large", "message": "The combined batch is limited to 250 MB."},
            )
        try:
            return job_registry.submit(client_id, recording_payloads, reference_payloads)
        except ValueError as error:
            raise _http_error(error) from error

    # Step 5. Let each browser session review and delete its own jobs.
    @app.get(f"{API_PREFIX}/jobs", response_model=JobListResponse, tags=["jobs"])
    def list_jobs(client_id: str = Depends(_client_id)) -> JobListResponse:
        """Return session-local job history without exposing uploaded bytes."""

        return job_registry.list(client_id)

    @app.get(f"{API_PREFIX}/jobs/{{job_id}}", response_model=JobSummary, tags=["jobs"])
    def get_job(job_id: str, client_id: str = Depends(_client_id)) -> JobSummary:
        """Return the latest processing state and result summaries for one job."""

        try:
            return job_registry.get(client_id, job_id)
        except JobNotFoundError as error:
            raise _http_error(error) from error

    @app.delete(
        f"{API_PREFIX}/jobs/{{job_id}}",
        status_code=status.HTTP_204_NO_CONTENT,
        tags=["jobs"],
    )
    def delete_job(job_id: str, client_id: str = Depends(_client_id)) -> Response:
        """Delete one finished session-local job and release its in-memory data."""

        try:
            job_registry.delete(client_id, job_id)
        except (JobNotFoundError, JobNotReadyError) as error:
            raise _http_error(error) from error
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    # Step 6. Serve reconstructed signals and overlays for a selected page.
    @app.get(
        f"{API_PREFIX}/jobs/{{job_id}}/documents/{{document_index}}/pages/{{page_index}}/signals",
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
        client_id: str = Depends(_client_id),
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
            raise _http_error(error) from error

    @app.get(
        f"{API_PREFIX}/jobs/{{job_id}}/documents/{{document_index}}/pages/{{page_index}}/source-overlay.png",
        tags=["results"],
    )
    def get_source_overlay(
        job_id: str,
        document_index: int,
        page_index: int,
        client_id: str = Depends(_client_id),
    ) -> Response:
        """Return the uploaded page with extracted trace centerlines overlaid."""

        try:
            data = job_registry.source_overlay(client_id, job_id, document_index, page_index)
        except (JobNotFoundError, JobNotReadyError, IndexError) as error:
            raise _http_error(error) from error
        return Response(content=data, media_type="image/png")

    # Step 7. Return a batch, a recording, or a single lead in the requested formats.
    @app.get(f"{API_PREFIX}/jobs/{{job_id}}/exports/batch", tags=["exports"])
    def export_batch(
        job_id: str,
        fs: Annotated[int, Query(ge=1, le=20_000)] = 500,
        formats: Annotated[str, Query()] = "csv,mat,wfdb",
        sweep: Annotated[float, Query(ge=1.0, le=1_000.0)] = 25.0,
        client_id: str = Depends(_client_id),
    ) -> Response:
        """Download selected formats for every successful page in one job."""

        try:
            payload = job_registry.batch_export(
                client_id,
                job_id,
                sampling_rate=fs,
                formats=_formats(formats),
                sweep_speed_mm_s=sweep,
            )
        except (JobNotFoundError, JobNotReadyError, ValueError) as error:
            raise _http_error(error) from error
        return _download_response(payload)

    @app.get(
        f"{API_PREFIX}/jobs/{{job_id}}/documents/{{document_index}}/pages/{{page_index}}/exports",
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
        client_id: str = Depends(_client_id),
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
                    formats=_formats(formats),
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
                    formats=_formats(formats),
                    sweep_speed_mm_s=sweep,
                )
        except (JobNotFoundError, JobNotReadyError, ValueError, IndexError) as error:
            raise _http_error(error) from error
        return _download_response(payload)

    # Step 8. Mount the compiled interface after the API routes so it cannot shadow them.
    frontend_dist = Path(__file__).resolve().parents[1] / "frontend" / "dist"
    if frontend_dist.is_dir():
        app.mount("/", StaticFiles(directory=frontend_dist, html=True), name="frontend")
    return app


app = create_app()

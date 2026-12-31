"""Request dependencies and upload validation."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from fastapi import Header, HTTPException, Request, UploadFile, status

from app.core.config import CLIENT_ID_PATTERN, MAX_UPLOAD_BYTES
from app.services.records import UploadPayload
from app.services.registry import JobRegistry


def get_registry(request: Request) -> JobRegistry:
    """Return the job registry owned by this application instance."""

    return request.app.state.job_registry


def client_address(request: Request) -> str:
    """Return the visitor's address, as nginx reports it, or the direct peer without a proxy."""

    # nginx overwrites this header. Without nginx a caller could forge it, which only matters locally.
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
    return forwarded or (request.client.host if request.client else "")


def client_id_header(x_session_id: Annotated[str, Header()]) -> str:
    """Validate the anonymous browser-session identifier used for job isolation."""

    if not CLIENT_ID_PATTERN.fullmatch(x_session_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "invalid_session", "message": "X-Session-ID is invalid."},
        )
    return x_session_id


async def read_upload(upload: UploadFile) -> UploadPayload:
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

"""Map service failures to public HTTP errors."""

from __future__ import annotations

from fastapi import HTTPException, status

from app.services.records import JobNotFoundError, JobNotReadyError, ServerBusyError


def http_error(error: Exception) -> HTTPException:
    """Map application-layer failures to stable public HTTP errors."""

    if isinstance(error, ServerBusyError):
        return HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": "server_busy", "message": str(error)},
            headers={"Retry-After": "60"},
        )
    if isinstance(error, JobNotFoundError):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "job_not_found", "message": "The requested job was not found. Results expire after a period without use."},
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

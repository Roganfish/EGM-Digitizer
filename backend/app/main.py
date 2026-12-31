"""Versioned FastAPI entry point for the intracardiac EGM research application."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api.v1 import router as v1_router
from app.core.config import API_PREFIX, CORS_ORIGINS, PURGE_INTERVAL_SECONDS, STATIC_DIR
from app.schemas import ErrorResponse
from app.services.registry import JobRegistry


def create_app(registry: JobRegistry | None = None) -> FastAPI:
    """Construct the API with an injectable registry for deterministic testing."""

    # Step 1. Share one in-memory job registry across requests.
    job_registry = registry or JobRegistry()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        """Expire unused jobs while serving, and release worker threads on shutdown."""

        async def purge() -> None:
            while True:
                await asyncio.sleep(PURGE_INTERVAL_SECONDS)
                job_registry.purge_expired()

        purging = asyncio.create_task(purge())
        yield
        purging.cancel()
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
    app.state.job_registry = job_registry
    app.add_middleware(
        CORSMiddleware,
        allow_origins=CORS_ORIGINS,
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Content-Type", "X-Session-ID"],
    )
    app.include_router(v1_router, prefix=API_PREFIX)

    # Step 3. Mount the compiled interface after the API routes so it cannot shadow them.
    if STATIC_DIR.is_dir():
        app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="frontend")
    return app


app = create_app()

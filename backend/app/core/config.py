"""Upload limits, API settings, and paths."""

import os
from pathlib import Path
import re

API_PREFIX = "/api/v1"
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_BATCH_BYTES = 250 * 1024 * 1024
MAX_BATCH_FILES = 64
CLIENT_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{8,128}$")



def _positive(name: str, default: int) -> int:
    """Read a positive whole number from the environment."""

    value = int(os.environ.get(name) or default)
    if value < 1:
        raise ValueError(f"{name} must be at least 1.")
    return value


# Jobs, uploads and results are held in memory, so they expire and are capped server-wide.
JOB_TTL_SECONDS = 60 * _positive("JOB_TTL_MINUTES", 60)  # since the job was last used
MAX_ACTIVE_JOBS = _positive("MAX_ACTIVE_JOBS", 8)  # queued or processing
# So that one visitor cannot take every slot; people behind one campus gateway share it.
MAX_ACTIVE_JOBS_PER_ADDRESS = _positive("MAX_ACTIVE_JOBS_PER_ADDRESS", 3)
MAX_STORED_JOBS = _positive("MAX_STORED_JOBS", 100)
MAX_STORED_BYTES = 1024 * 1024 * _positive("MAX_STORED_MB", 1024)  # uploaded bytes across all jobs
MAX_BATCH_PAGES = _positive("MAX_BATCH_PAGES", 200)  # each takes seconds to analyze
PURGE_INTERVAL_SECONDS = 60

# The Vite dev server, for setups that call the API directly instead of through its proxy.
CORS_ORIGINS = ["http://127.0.0.1:5173", "http://localhost:5173"]

# The compiled web interface. The API serves it when present; in the production stack nginx does.
STATIC_DIR = Path(os.environ.get("STATIC_DIR") or Path(__file__).resolve().parents[3] / "frontend" / "dist")

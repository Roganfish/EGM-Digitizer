"""Upload limits, API settings, and paths."""

import os
from pathlib import Path
import re

API_PREFIX = "/api/v1"
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_BATCH_BYTES = 250 * 1024 * 1024
MAX_BATCH_FILES = 64
CLIENT_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{8,128}$")

# The Vite dev server, for setups that call the API directly instead of through its proxy.
CORS_ORIGINS = ["http://127.0.0.1:5173", "http://localhost:5173"]

# The compiled web interface. The API serves it when present; in the production stack nginx does.
STATIC_DIR = Path(os.environ.get("STATIC_DIR") or Path(__file__).resolve().parents[3] / "frontend" / "dist")

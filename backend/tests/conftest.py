"""Shared API test fixtures."""

from __future__ import annotations

from pathlib import Path
import time

from fastapi.testclient import TestClient
import pytest

from app.main import create_app

# The repository's examples/ folder; inside the dev container it is mounted at /examples.
EXAMPLES = next(
    path for path in (Path(__file__).resolve().parents[2] / "examples", Path("/examples")) if path.is_dir()
)
SESSION = {"X-Session-ID": "pytest-session-0001"}


@pytest.fixture(scope="session")
def client():
    """One application, and so one OCR engine, for the whole run."""

    with TestClient(create_app(), headers=SESSION) as test_client:
        yield test_client


@pytest.fixture(scope="session")
def run_job(client):
    """Submit example files and wait for the finished job."""

    def run(recordings: list[str], references: list[str] | None = None) -> dict:
        files = [("recordings", (name, (EXAMPLES / name).read_bytes())) for name in recordings]
        files += [("references", (name, (EXAMPLES / name).read_bytes())) for name in references or []]
        response = client.post("/api/v1/jobs", files=files)
        assert response.status_code == 202, response.text
        url = f"/api/v1/jobs/{response.json()['id']}"
        deadline = time.monotonic() + 180
        while (job := client.get(url).json())["status"] in ("queued", "processing"):
            assert time.monotonic() < deadline, "job did not finish"
            time.sleep(0.2)
        return job

    return run

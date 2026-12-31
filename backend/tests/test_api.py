"""Request validation, limits, and isolation between browser sessions."""

from __future__ import annotations

from app.core.config import MAX_UPLOAD_BYTES


def test_health(client):
    body = client.get("/api/v1/health").json()
    assert body["status"] == "ok"
    assert body["service"] == "intracardiac-egm-digitizer"
    assert body["pipeline_version"]


def test_session_header_is_validated(client):
    response = client.get("/api/v1/jobs", headers={"X-Session-ID": "short"})
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "invalid_session"


def test_rejects_other_file_types_and_false_signatures(client):
    for name, code in (("notes.txt", "unsupported_file"), ("fake.png", "invalid_file")):
        response = client.post("/api/v1/jobs", files=[("recordings", (name, b"hello"))])
        assert response.status_code == 415
        assert response.json()["detail"]["code"] == code


def test_rejects_oversized_upload(client):
    data = b"%PDF-" + b"0" * MAX_UPLOAD_BYTES
    response = client.post("/api/v1/jobs", files=[("recordings", ("big.pdf", data))])
    assert response.status_code == 413
    assert response.json()["detail"]["code"] == "file_too_large"


def test_jobs_are_private_to_their_session(client, run_job):
    job = run_job(["egm.png"])
    other = {"X-Session-ID": "another-session-0002"}
    assert client.get("/api/v1/jobs", headers=other).json() == {"jobs": []}
    assert client.get(f"/api/v1/jobs/{job['id']}", headers=other).status_code == 404
    assert client.delete(f"/api/v1/jobs/{job['id']}", headers=other).status_code == 404

    assert client.delete(f"/api/v1/jobs/{job['id']}").status_code == 204
    assert client.get(f"/api/v1/jobs/{job['id']}").status_code == 404


def test_export_settings_are_checked(client, run_job):
    job = run_job(["egm.png"])
    batch = f"/api/v1/jobs/{job['id']}/exports/batch"
    assert client.get(f"{batch}?formats=xls").status_code == 400
    assert client.get(f"{batch}?fs=0").status_code == 422
    assert client.get(f"/api/v1/jobs/{job['id']}/documents/0/pages/9/signals").status_code == 404


def test_busy_server_answers_429_and_keeps_running_jobs():
    from unittest.mock import Mock

    from fastapi.testclient import TestClient

    from app.main import create_app
    from app.services.registry import JobRegistry

    registry = JobRegistry(max_active_jobs=1)
    registry._executor = Mock()  # the first job stays queued
    with TestClient(create_app(registry), headers={"X-Session-ID": "busy-session-01"}) as client:
        files = [("recordings", ("a.png", b"\x89PNG\r\n\x1a\n"))]
        assert client.post("/api/v1/jobs", files=files).status_code == 202
        response = client.post("/api/v1/jobs", files=files)
    assert response.status_code == 429
    assert response.json()["detail"]["code"] == "server_busy"
    assert response.headers["retry-after"] == "60"


def test_unused_jobs_are_purged_while_the_server_runs(monkeypatch):
    import time

    from fastapi.testclient import TestClient

    from app import main
    from app.services.registry import JobRegistry

    monkeypatch.setattr(main, "PURGE_INTERVAL_SECONDS", 0.01)
    registry = JobRegistry()
    calls = []
    monkeypatch.setattr(registry, "purge_expired", lambda: calls.append(1))
    with TestClient(main.create_app(registry)):
        time.sleep(0.2)
    assert calls


def test_the_address_nginx_reports_counts_towards_the_per_address_cap():
    from unittest.mock import Mock

    from fastapi.testclient import TestClient

    from app.main import create_app
    from app.services.registry import JobRegistry

    registry = JobRegistry(max_active_per_address=1)
    registry._executor = Mock()
    files = [("recordings", ("a.png", b"\x89PNG\r\n\x1a\n"))]
    with TestClient(create_app(registry), headers={"X-Session-ID": "address-session-1"}) as client:

        def send(address):
            return client.post("/api/v1/jobs", files=files, headers={"X-Forwarded-For": address})

        assert send("203.0.113.5").status_code == 202
        assert send("203.0.113.5").status_code == 429
        assert send("203.0.113.6").status_code == 202

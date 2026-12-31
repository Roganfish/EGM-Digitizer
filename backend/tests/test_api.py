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

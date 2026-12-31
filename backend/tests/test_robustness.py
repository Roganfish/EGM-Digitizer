"""Hostile or awkward inputs must fail cleanly, without harming other files or other users."""

from __future__ import annotations

from io import BytesIO
import struct
import zlib

from PIL import Image
import pytest

from .conftest import EXAMPLES


def png_claiming(width: int, height: int) -> bytes:
    """A tiny PNG whose header announces an enormous image."""

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(b"\0")) + chunk(b"IEND", b"")


def blank_png(width: int, height: int) -> bytes:
    buffer = BytesIO()
    Image.new("L", (width, height), 255).save(buffer, format="PNG")
    return buffer.getvalue()


def finish(client, files) -> dict:
    import time

    response = client.post("/api/v1/jobs", files=files)
    assert response.status_code == 202, response.text
    url = f"/api/v1/jobs/{response.json()['id']}"
    for _ in range(600):
        job = client.get(url).json()
        if job["status"] not in ("queued", "processing"):
            return job
        time.sleep(0.2)
    pytest.fail(f"job never finished: {job['status']}")


@pytest.mark.parametrize("bad", [png_claiming(20_000, 20_000), blank_png(131_100, 190), blank_png(190, 131_100)], ids=["decompression-bomb", "very-wide", "very-tall"])
def test_a_bad_image_fails_alone_and_the_rest_of_the_batch_is_kept(client, bad):
    good = (EXAMPLES / "egm.png").read_bytes()
    job = finish(client, [("recordings", ("bad.png", bad)), ("recordings", ("egm.png", good))])
    assert job["status"] == "completed_with_errors"
    assert [document["source_name"] for document in job["documents"]] == ["egm.png"]
    assert job["errors"][0].startswith("bad.png:")


@pytest.mark.parametrize("name", ["scan – 2.png", "Screenshot 2026\u202fPM.png", "心电图.png", "my report.png"])
def test_exports_work_for_any_file_name(client, name):
    job = finish(client, [("recordings", (name, (EXAMPLES / "egm.png").read_bytes()))])
    page = f"/api/v1/jobs/{job['id']}/documents/0/pages/0"
    for url in (f"{page}/exports", f"{page}/exports?lead=0", f"/api/v1/jobs/{job['id']}/exports/batch"):
        response = client.get(url)
        assert response.status_code == 200, (url, response.text)
        assert response.headers["content-disposition"].isascii()


def test_an_enormous_export_is_refused(client):
    job = finish(client, [("recordings", ("egm.png", (EXAMPLES / "egm.png").read_bytes()))])
    page = f"/api/v1/jobs/{job['id']}/documents/0/pages/0"
    for url in (f"{page}/exports?sweep=1&fs=20000", f"/api/v1/jobs/{job['id']}/exports/batch?sweep=1&fs=20000"):
        response = client.get(url)
        assert response.status_code == 400
        assert "too large" in response.json()["detail"]["message"]


def test_a_batch_with_too_many_pages_is_refused_before_processing(client, monkeypatch):
    monkeypatch.setattr("app.services.registry.MAX_BATCH_PAGES", 2)
    job = finish(client, [("recordings", ("multipage_report.pdf", (EXAMPLES / "multipage_report.pdf").read_bytes()))])
    assert job["status"] == "failed"
    assert "pages" in job["errors"][0]

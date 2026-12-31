"""End-to-end results for the three example files, as the README describes them."""

from __future__ import annotations

from io import BytesIO
from zipfile import ZipFile

import pytest


def pages(job: dict) -> list[dict]:
    return job["documents"][0]["pages"]


@pytest.fixture(scope="module")
def pdf_job(run_job):
    return run_job(["multipage_report.pdf"])


@pytest.fixture(scope="module")
def png_job(run_job):
    return run_job(["egm.png"], ["egm_reference.png"])


def test_pdf_skips_the_interval_plot_and_reads_two_pages(pdf_job):
    assert pdf_job["status"] == "completed"
    assert pdf_job["documents"][0]["ignored_pages"][0].startswith("Page 1:")
    assert [page["page_number"] for page in pages(pdf_job)] == [2, 3]
    assert [[lead["samples"] for lead in page["leads"]] for page in pages(pdf_job)] == [[9265, 9265], [5702, 5702]]
    for page in pages(pdf_job):
        assert page["amplitude_unit"] == "mV"
        assert [lead["name"] for lead in page["leads"]] == ["EGM1: RVtip to RVring", "EGM2: Can to RVcoil"]


def test_png_with_reference_is_calibrated_in_millivolts(png_job):
    (page,) = pages(png_job)
    assert page["amplitude_unit"] == "mV"
    assert page["amplitude_calibrated"] is True
    assert [lead["name"] for lead in page["leads"]] == ["EGM1: Atip to Aring", "EGM3: RVtip to RVring"]
    assert [lead["samples"] for lead in page["leads"]] == [5201, 5201]


def test_png_without_reference_stays_in_grid_divisions(run_job):
    (page,) = pages(run_job(["egm.png"]))
    assert page["amplitude_unit"] == "grid_division"
    assert page["amplitude_calibrated"] is False


def test_signals_and_overlay(client, png_job):
    page = f"/api/v1/jobs/{png_job['id']}/documents/0/pages/0"
    series = client.get(f"{page}/signals?max_points=500").json()["series"]
    assert len(series) == 2
    assert all(len(lead["time_s"]) == len(lead["amplitude"]) == lead["displayed_samples"] for lead in series)
    overlay = client.get(f"{page}/source-overlay.png")
    assert overlay.headers["content-type"] == "image/png"
    assert overlay.content.startswith(b"\x89PNG")


def test_exports(client, png_job, pdf_job):
    page = f"/api/v1/jobs/{png_job['id']}/documents/0/pages/0"
    recording = ZipFile(BytesIO(client.get(f"{page}/exports").content))
    assert sorted(recording.namelist()) == ["egm.csv", "egm.dat", "egm.hea", "egm.mat"]

    lead = client.get(f"{page}/exports?lead=1&formats=csv&fs=1000")
    assert lead.headers["content-disposition"] == 'attachment; filename="egm_lead02.csv"'

    batch = ZipFile(BytesIO(client.get(f"/api/v1/jobs/{pdf_job['id']}/exports/batch?formats=csv").content))
    assert batch.namelist() == [
        "001_multipage_report_page002/multipage_report_page002.csv",
        "002_multipage_report_page003/multipage_report_page003.csv",
    ]

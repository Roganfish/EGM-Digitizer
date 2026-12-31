"""Upload names, page limits, and decoded-size limits."""

from __future__ import annotations

from io import BytesIO

from PIL import Image
import pymupdf
import pytest

from app.algorithm import uploads
from app.algorithm.uploads import build_uploaded_sources, load_uploaded_image, uploaded_page_count


def png(width: int = 20, height: int = 10) -> bytes:
    buffer = BytesIO()
    Image.new("L", (width, height), 255).save(buffer, format="PNG")
    return buffer.getvalue()


def pdf(pages: int = 1, width: float = 200, height: float = 100) -> bytes:
    document = pymupdf.open()
    for _ in range(pages):
        document.new_page(width=width, height=height)
    return document.tobytes()


def source(name: str, data: bytes):
    return build_uploaded_sources([(name, data)])[0]


@pytest.mark.parametrize("name", ["", "   ", "../x.png", "a/../../x.png", "/etc/x.png", "C:\\x.png", "folder/", "a\0.png"])
def test_rejects_unsafe_names(name):
    with pytest.raises(ValueError):
        source(name, b"")


def test_identical_uploads_collapse_and_conflicting_ones_fail():
    assert len(build_uploaded_sources([("a.png", b"1"), ("a.png", b"1")])) == 1
    with pytest.raises(ValueError):
        build_uploaded_sources([("a.png", b"1"), ("A.PNG", b"2")])


def test_reads_png_and_pdf_pages():
    assert load_uploaded_image(source("a.png", png())).size == (20, 10)
    report = source("a.pdf", pdf(pages=3))
    assert uploaded_page_count(report) == 3
    with pytest.raises(IndexError):
        load_uploaded_image(report, page_number=4)


def test_rejects_too_many_pages():
    with pytest.raises(ValueError, match="pages"):
        uploaded_page_count(source("a.pdf", pdf(pages=uploads.MAX_UPLOADED_PDF_PAGES + 1)))


def test_rejects_oversized_images_and_pages(monkeypatch):
    monkeypatch.setattr(uploads, "MAX_DECODED_PIXELS", 100)
    with pytest.raises(ValueError, match="pixel"):
        load_uploaded_image(source("a.png", png()))
    with pytest.raises(ValueError, match="pixel"):
        load_uploaded_image(source("a.pdf", pdf()))

"""Adapt browser-uploaded EGM files to the existing in-memory processing pipeline."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from io import BytesIO
from math import ceil
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal

from PIL import Image

from .sources import PDF_RENDER_DPI, SourceRecord, _pdf_backend, describe_source


_UPLOAD_ROOT = Path("/uploaded")
MAX_UPLOADED_PDF_PAGES = 100
MAX_DECODED_PIXELS = 25_000_000
# The grid analysis allocates by the longest side, so a thin strip can cost gigabytes.
MAX_SIDE_PIXELS = 12_000


@dataclass(frozen=True, slots=True)
class UploadedSource:
    """Pair a virtual source record with its immutable browser-uploaded bytes."""

    record: SourceRecord
    data: bytes


# Step 1. Reject unsafe upload names before creating virtual paths.
def _validated_relative_path(name: str) -> Path:
    """Normalize one browser-provided name while rejecting unsafe or empty paths."""

    if not isinstance(name, str):
        raise TypeError("Uploaded source names must be strings.")
    if not name.strip() or "\x00" in name:
        raise ValueError("Uploaded source names cannot be empty.")

    normalized_name = name.replace("\\", "/")
    posix_path = PurePosixPath(normalized_name)
    windows_path = PureWindowsPath(name)
    if posix_path.is_absolute() or windows_path.is_absolute() or windows_path.drive:
        raise ValueError("Uploaded source paths must be relative.")
    if normalized_name.endswith("/") or any(part == ".." for part in posix_path.parts):
        raise ValueError("Uploaded source paths cannot contain parent traversal or an empty name.")
    if not posix_path.name.strip():
        raise ValueError("Uploaded source names cannot be empty.")
    return Path(*posix_path.parts)


# Step 2. Associate each name with its bytes and reject conflicting duplicates.
def build_uploaded_sources(items: Iterable[tuple[str, bytes]]) -> tuple[UploadedSource, ...]:
    """Build deterministic virtual source records from browser-uploaded names and bytes."""

    sources: list[UploadedSource] = []
    sources_by_path: dict[str, UploadedSource] = {}
    for name, data in items:
        if not isinstance(data, bytes):
            raise TypeError("Uploaded source payloads must be bytes.")

        relative_path = _validated_relative_path(name)
        if len(relative_path.parts) == 1:
            relative_path = Path("upload", relative_path.name)

        record = describe_source(_UPLOAD_ROOT / relative_path, root=_UPLOAD_ROOT)
        candidate = UploadedSource(record=record, data=data)
        path_key = record.relative_path.as_posix().casefold()
        previous = sources_by_path.get(path_key)
        if previous is not None:
            if previous != candidate:
                raise ValueError("Conflicting uploads resolve to the same relative path.")
            continue
        sources_by_path[path_key] = candidate
        sources.append(candidate)
    return tuple(sources)


# Step 3. Count the pages and enforce the PDF page limit before rendering.
def uploaded_page_count(source: UploadedSource) -> int:
    """Return the number of pages represented by an uploaded PNG or PDF."""

    if source.record.file_type == "png":
        return 1
    if source.record.file_type == "pdf":
        fitz = _pdf_backend()
        with fitz.open(stream=source.data, filetype="pdf") as document:
            page_count = len(document)
            if page_count > MAX_UPLOADED_PDF_PAGES:
                raise ValueError(
                    f"Uploaded PDFs are limited to {MAX_UPLOADED_PDF_PAGES} pages."
                )
            return page_count
    raise ValueError(f"Unsupported source type: {source.record.file_type or '<none>'}")


def _check_size(width: int, height: int, what: str) -> None:
    """Refuse an image that would be too costly to decode and analyze."""

    if width * height > MAX_DECODED_PIXELS:
        raise ValueError(f"The {what} exceeds the decoded-pixel limit.")
    if max(width, height) > MAX_SIDE_PIXELS:
        raise ValueError(f"The {what} is longer than {MAX_SIDE_PIXELS} pixels on one side.")


# Step 4. Decode the requested page in grayscale for analysis or in color for display.
def load_uploaded_image(
    source: UploadedSource,
    page_number: int = 1,
    pdf_dpi: int = PDF_RENDER_DPI,
    *,
    mode: Literal["L", "RGB"] = "L",
) -> Image.Image:
    """Load grayscale analysis pixels, or original RGB pixels for source overlays."""

    if page_number < 1:
        raise ValueError("Page numbers start at 1.")
    if source.record.file_type == "png":
        if page_number != 1:
            raise ValueError("PNG inputs have only page 1.")
        try:
            with Image.open(BytesIO(source.data)) as image:
                _check_size(image.width, image.height, "uploaded image")
                return image.convert(mode)
        except Image.DecompressionBombError as error:
            raise ValueError("The uploaded image exceeds the decoded-pixel limit.") from error
    if source.record.file_type == "pdf":
        if pdf_dpi <= 0:
            raise ValueError("PDF render DPI must be positive.")
        fitz = _pdf_backend()
        with fitz.open(stream=source.data, filetype="pdf") as document:
            if len(document) > MAX_UPLOADED_PDF_PAGES:
                raise ValueError(
                    f"Uploaded PDFs are limited to {MAX_UPLOADED_PDF_PAGES} pages."
                )
            if page_number > len(document):
                raise IndexError(
                    f"PDF has {len(document)} pages; page {page_number} was requested."
                )
            page = document.load_page(page_number - 1)
            scale = pdf_dpi / 72.0
            _check_size(ceil(page.rect.width * scale), ceil(page.rect.height * scale), "rendered PDF page")
            pixmap = page.get_pixmap(dpi=pdf_dpi, colorspace=fitz.csRGB, alpha=False)
            # Render in RGB first so Pillow applies the same grayscale conversion to both formats.
            return Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples).convert(mode)
    raise ValueError(f"Unsupported source type: {source.record.file_type or '<none>'}")


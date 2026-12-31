"""Describe uploaded files without opening local paths."""

from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from types import ModuleType


# Step 1. Keep every PDF page at the same rendering resolution.
PDF_RENDER_DPI = 400
SUPPORTED_SUFFIXES = frozenset({".png", ".pdf"})


# Step 2. Keep only the virtual paths and format needed to process an upload.
@dataclass(frozen=True, slots=True)
class SourceRecord:
    path: Path
    relative_path: Path
    file_type: str


# Step 3. Load the PDF reader only when a PDF needs to be opened.
def _pdf_backend() -> ModuleType:
    try:
        return import_module("pymupdf")
    except ModuleNotFoundError as exc:
        raise RuntimeError("PDF support requires the PyMuPDF package.") from exc


# Step 4. Check the extension and preserve the relative path for duplicate detection.
def describe_source(path: str | Path, root: str | Path | None = None) -> SourceRecord:
    source_path = Path(path)
    suffix = source_path.suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise ValueError(f"Unsupported source type: {source_path.suffix or '<none>'}")
    relative_path = source_path.relative_to(root) if root is not None else Path(source_path.name)
    return SourceRecord(source_path, relative_path, suffix.removeprefix("."))

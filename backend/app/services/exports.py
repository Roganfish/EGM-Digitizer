"""Export settings validation, serialization, and download packaging."""

from __future__ import annotations

from io import BytesIO
from math import isfinite
from pathlib import Path
import re
from zipfile import ZIP_DEFLATED, ZipFile

from app.algorithm.automatic import AutomaticPage
from app.algorithm.config import SECONDS_PER_SMALL_GRID
from app.algorithm.exporters import export_result_bytes
from app.algorithm.models import DigitizationResult

from .records import DownloadPayload


SUPPORTED_FORMATS = frozenset({"csv", "mat", "wfdb"})
MIN_SAMPLING_RATE_HZ = 1
MAX_SAMPLING_RATE_HZ = 20_000
MIN_SWEEP_SPEED_MM_S = 1.0
MAX_SWEEP_SPEED_MM_S = 1_000.0
# Samples over all leads of one download; about 1 GB of memory and well above ordinary reports.
MAX_EXPORT_SAMPLES = 10_000_000


def seconds_per_grid(sweep_speed_mm_s: float) -> float:
    """Convert a 1 mm small-grid sweep speed into seconds per small grid."""

    if not isfinite(sweep_speed_mm_s) or not (
        MIN_SWEEP_SPEED_MM_S <= sweep_speed_mm_s <= MAX_SWEEP_SPEED_MM_S
    ):
        raise ValueError("Sweep speed must be between 1 and 1000 mm/s.")
    return 1.0 / sweep_speed_mm_s


def export_stem(source_name: str, page: AutomaticPage, page_count: int) -> str:
    """Create a stable page-aware export stem for the Web API."""

    # Downloads travel in an HTTP header and WFDB names are ASCII; matches exportStem in the web app.
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(source_name).stem).strip("._") or "egm_recording"
    if page_count > 1:
        stem = f"{stem}_page{page.page_number:03d}"
    return f"{stem}_part{page.part_number:02d}" if page.part_number is not None else stem


def check_export_size(results, sampling_rate: int, seconds_per_grid: float) -> None:
    """Refuse a download whose resampled signals would not fit in memory."""

    scale = seconds_per_grid / SECONDS_PER_SMALL_GRID
    total = sum(
        int(float(lead.time_s[-1]) * scale * sampling_rate) + 1 for result in results for lead in result.leads
    )
    if total > MAX_EXPORT_SAMPLES:
        raise ValueError(
            "This download is too large. Lower the sampling rate, raise the sweep speed, or download fewer pages."
        )


def serialized_files(
    result: DigitizationResult,
    stem: str,
    formats: frozenset[str],
) -> tuple[tuple[str, bytes], ...]:
    """Serialize one result into only the requested research formats."""

    bundle = export_result_bytes(result, include_mat="mat" in formats, stem=stem)
    files: list[tuple[str, bytes]] = []
    if "csv" in formats:
        files.append((bundle.csv_filename, bundle.csv_bytes))
    if "mat" in formats and bundle.mat_filename and bundle.mat_bytes is not None:
        files.append((bundle.mat_filename, bundle.mat_bytes))
    if "wfdb" in formats:
        files.extend(
            (
                (bundle.wfdb_header_filename, bundle.wfdb_header_bytes),
                (bundle.wfdb_data_filename, bundle.wfdb_data_bytes),
            )
        )
    return tuple(files)


def package_download(
    files: tuple[tuple[str, bytes], ...],
    package_name: str,
) -> DownloadPayload:
    """Return one direct file or a ZIP package for a multi-file export."""

    if len(files) == 1:
        filename, data = files[0]
        media_type = "text/csv" if filename.endswith(".csv") else "application/octet-stream"
        return DownloadPayload(data=data, filename=filename, media_type=media_type)
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        for filename, data in files:
            archive.writestr(filename, data)
    return DownloadPayload(
        data=buffer.getvalue(),
        filename=f"{package_name}.zip",
        media_type="application/zip",
    )


def validate_export_settings(sampling_rate: int,
    formats: frozenset[str],
    sweep_speed_mm_s: float,
) -> float:
    """Validate output settings and return seconds per selected small grid."""

    if not MIN_SAMPLING_RATE_HZ <= sampling_rate <= MAX_SAMPLING_RATE_HZ:
        raise ValueError("Sampling rate must be between 1 and 20000 Hz.")
    if not formats:
        raise ValueError("Select at least one output format.")
    unsupported = formats - SUPPORTED_FORMATS
    if unsupported:
        raise ValueError(f"Unsupported output format: {sorted(unsupported)[0]}.")
    return seconds_per_grid(sweep_speed_mm_s)

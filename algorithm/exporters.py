"""Build CSV, MAT, and WFDB downloads in memory."""

from __future__ import annotations

import csv
from dataclasses import dataclass, replace
from io import BytesIO, StringIO
from pathlib import Path
import re

import numpy as np
from numpy.typing import NDArray
from scipy.interpolate import PchipInterpolator
from scipy.io import savemat

from .config import AMPLITUDE_UNIT, SECONDS_PER_SMALL_GRID
from .models import DigitizationResult, LeadSignal


FloatArray = NDArray[np.float64]
WFDB_INVALID_SAMPLE = -32768
WFDB_MAX_VALID_SAMPLE = 32767
WFDB_MAX_GAIN = 1_000_000.0


@dataclass(frozen=True, slots=True)
class ExportBundle:
    """Hold browser-ready export payloads and their suggested download filenames."""

    csv_bytes: bytes
    mat_bytes: bytes | None
    wfdb_header_bytes: bytes
    wfdb_data_bytes: bytes
    csv_filename: str
    mat_filename: str | None
    wfdb_header_filename: str
    wfdb_data_filename: str


def _output_stem(result: DigitizationResult, stem: str | None) -> str:
    """Create a filesystem-safe output stem from an override or source name."""

    raw_stem = stem if stem is not None else Path(result.source_name).stem
    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_stem).strip("._")
    if not safe_stem:
        raise ValueError("The export filename stem is empty after normalization.")
    return safe_stem


def _validate_result(result: DigitizationResult) -> None:
    """Confirm that a result follows the app's amplitude and sampling contract."""

    if result.output_fs_hz <= 0:
        raise ValueError("The output sampling rate must be positive.")
    if result.amplitude_unit not in {AMPLITUDE_UNIT, "mV"}:
        raise ValueError(f"Unsupported amplitude unit: {result.amplitude_unit!r}.")
    if result.amplitude_calibrated != (result.amplitude_unit == "mV"):
        raise ValueError("Amplitude calibration state and unit are inconsistent.")
    if not result.leads:
        raise ValueError("A digitization result must contain at least one lead.")

    seen_indices: set[int] = set()
    for lead in result.leads:
        if lead.index in seen_indices:
            raise ValueError(f"Duplicate lead index: {lead.index}.")
        seen_indices.add(lead.index)
        if lead.fs_hz != result.output_fs_hz:
            raise ValueError(
                f"Lead {lead.index} has fs_hz={lead.fs_hz}, expected {result.output_fs_hz}."
            )
        if lead.amplitude_grid.ndim != 1 or lead.time_s.ndim != 1:
            raise ValueError(f"Lead {lead.index} arrays must be one-dimensional.")
        if lead.amplitude_grid.size != lead.time_s.size:
            raise ValueError(f"Lead {lead.index} has unequal time and amplitude lengths.")
        if lead.amplitude_grid.size == 0:
            raise ValueError(f"Lead {lead.index} is empty.")


def _export_lead_label(lead: LeadSignal) -> str:
    """Combine the stable lead index with its configuration when OCR supplied one."""

    position = f"Lead{lead.index:02d}"
    name = lead.name.strip()
    if re.fullmatch(r"Lead\d+", name, flags=re.IGNORECASE):
        return position
    configuration = name.split(":", 1)[1].strip() if ":" in name else name
    return f"{position}: {configuration}" if configuration else position


def build_wide_signals(
    result: DigitizationResult,
) -> tuple[FloatArray, FloatArray, tuple[str, ...]]:
    """Pad all leads with NaN on one zero-based selected-rate time vector."""

    _validate_result(result)
    sample_count = max(lead.amplitude_grid.size for lead in result.leads)
    time_s = np.arange(sample_count, dtype=np.float64) / result.output_fs_hz
    signals = np.full((sample_count, len(result.leads)), np.nan, dtype=np.float64)
    for column, lead in enumerate(result.leads):
        signals[: lead.amplitude_grid.size, column] = lead.amplitude_grid
    columns = tuple(_export_lead_label(lead) for lead in result.leads)
    return time_s, signals, columns


def resample_result(
    result: DigitizationResult,
    output_fs_hz: int,
    seconds_per_grid: float = SECONDS_PER_SMALL_GRID,
) -> DigitizationResult:
    """Apply a sweep-speed time scale and resample every lead using PCHIP."""

    _validate_result(result)
    if output_fs_hz <= 0:
        raise ValueError("The selected sampling rate must be positive.")
    if not np.isfinite(seconds_per_grid) or seconds_per_grid <= 0:
        raise ValueError("Seconds per small grid must be a positive finite value.")
    time_scale = seconds_per_grid / SECONDS_PER_SMALL_GRID
    if output_fs_hz == result.output_fs_hz and np.isclose(time_scale, 1.0):
        return result
    resampled_leads = []
    for lead in result.leads:
        source_time_s = lead.time_s * time_scale
        sample_count = int(np.floor(float(source_time_s[-1]) * output_fs_hz)) + 1
        time_s = np.arange(sample_count, dtype=np.float64) / output_fs_hz
        amplitude = PchipInterpolator(source_time_s, lead.amplitude_grid)(time_s)
        resampled_leads.append(
            replace(
                lead,
                time_s=time_s,
                amplitude_grid=np.asarray(amplitude, dtype=np.float64),
                fs_hz=output_fs_hz,
            )
        )
    return replace(
        result,
        leads=tuple(resampled_leads),
        output_fs_hz=output_fs_hz,
        effective_pixel_rate_hz=result.effective_pixel_rate_hz / time_scale,
    )


def select_result_lead(result: DigitizationResult, lead_position: int) -> DigitizationResult:
    """Create an export-safe result containing one selected lead only."""

    _validate_result(result)
    if not 0 <= lead_position < len(result.leads):
        raise IndexError("The selected lead position is outside the result.")
    return replace(
        result,
        leads=(result.leads[lead_position],),
        lead_mv_per_grid=(result.lead_mv_per_grid[lead_position],),
    )


def _wfdb_signal_name(name: str) -> str:
    """Convert one OCR lead name into safe single-line WFDB header text."""

    printable = "".join(character if 32 <= ord(character) <= 126 else "_" for character in name)
    return " ".join(printable.split()) or "Unnamed lead"


def _wfdb_record_name(stem: str) -> str:
    """Restrict a filename stem to the characters allowed in a WFDB record name."""

    record_name = re.sub(r"[^A-Za-z0-9_]+", "_", stem).strip("_")
    return record_name or "egm_record"


def _wfdb_gain(signal: FloatArray) -> float:
    """Choose a per-lead ADC gain that preserves precision without int16 overflow."""

    finite = signal[np.isfinite(signal)]
    if finite.size == 0:
        return 200.0
    peak = float(np.max(np.abs(finite)))
    if peak == 0.0:
        return 200.0
    unconstrained = WFDB_MAX_VALID_SAMPLE / peak
    return max(np.finfo(np.float64).eps, min(WFDB_MAX_GAIN, unconstrained))


def _build_wfdb(
    record_name: str,
    signals: FloatArray,
    columns: tuple[str, ...],
    result: DigitizationResult,
) -> tuple[bytes, bytes]:
    """Build a standard format-16 WFDB header and multiplexed signal payload."""

    gains = tuple(_wfdb_gain(signals[:, index]) for index in range(signals.shape[1]))
    digital = np.full(signals.shape, WFDB_INVALID_SAMPLE, dtype=np.int16)
    for index, gain in enumerate(gains):
        finite = np.isfinite(signals[:, index])
        scaled = np.rint(signals[finite, index] * gain)
        digital[finite, index] = np.clip(
            scaled, -WFDB_MAX_VALID_SAMPLE, WFDB_MAX_VALID_SAMPLE
        ).astype(np.int16)

    data_filename = f"{record_name}.dat"
    header_lines = [
        f"{record_name} {signals.shape[1]} {result.output_fs_hz} {signals.shape[0]}"
    ]
    unit = "mV" if result.amplitude_unit == "mV" else "grid_division"
    for index, (column, lead, gain) in enumerate(
        zip(columns, result.leads, gains, strict=True)
    ):
        channel = digital[:, index].astype(np.int64)
        checksum = int(np.sum(channel) % 65536)
        if checksum >= 32768:
            checksum -= 65536
        initial_value = int(channel[0])
        description = _wfdb_signal_name(column)
        header_lines.append(
            f"{data_filename} 16 {gain:.12g}(0)/{unit} 16 0 "
            f"{initial_value} {checksum} 0 {description}"
        )
    header_bytes = ("\n".join(header_lines) + "\n").encode("ascii")
    data_bytes = digital.astype("<i2", copy=False).tobytes(order="C")
    return header_bytes, data_bytes


def export_result_bytes(
    result: DigitizationResult,
    include_mat: bool = False,
    stem: str | None = None,
) -> ExportBundle:
    """Serialize CSV and optional MAT signals for browser download responses."""

    # Step 1. Build safe filenames for the selected recording or lead.
    safe_stem = _output_stem(result, stem)
    wfdb_record_name = _wfdb_record_name(safe_stem)
    csv_filename = f"{safe_stem}.csv"
    mat_filename = f"{safe_stem}.mat" if include_mat else None
    wfdb_header_filename = f"{wfdb_record_name}.hea"
    wfdb_data_filename = f"{wfdb_record_name}.dat"

    # Step 2. Align the leads on a common time axis and build the WFDB header and samples.
    time_s, signals, columns = build_wide_signals(result)
    wfdb_header_bytes, wfdb_data_bytes = _build_wfdb(
        wfdb_record_name, signals, columns, result
    )

    # Step 3. Write one CSV row per sample and preserve missing amplitudes.
    csv_buffer = StringIO(newline="")
    writer = csv.writer(csv_buffer)
    writer.writerow(("time_s", *columns))
    for row_index, time_value in enumerate(time_s):
        amplitudes = (
            "NaN" if np.isnan(value) else format(float(value), ".17g")
            for value in signals[row_index]
        )
        writer.writerow((format(float(time_value), ".17g"), *amplitudes))
    csv_bytes = csv_buffer.getvalue().encode("utf-8")

    # Step 4. Include the sampling rate, labels, and units when a MAT file is requested.
    mat_bytes: bytes | None = None
    if include_mat:
        mat_buffer = BytesIO()
        savemat(
            mat_buffer,
            {
                "signals": signals,
                "time": time_s[:, np.newaxis],
                "fs": result.output_fs_hz,
                "lead_columns": np.asarray(columns, dtype=object),
                "lead_names": np.asarray(columns, dtype=object),
                "amplitude_unit": result.amplitude_unit,
            },
            do_compression=True,
        )
        mat_bytes = mat_buffer.getvalue()

    # Step 5. Return file names and bytes without writing recordings to disk.
    return ExportBundle(
        csv_bytes=csv_bytes,
        mat_bytes=mat_bytes,
        wfdb_header_bytes=wfdb_header_bytes,
        wfdb_data_bytes=wfdb_data_bytes,
        csv_filename=csv_filename,
        mat_filename=mat_filename,
        wfdb_header_filename=wfdb_header_filename,
        wfdb_data_filename=wfdb_data_filename,
    )

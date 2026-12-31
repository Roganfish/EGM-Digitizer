"""Small data models returned by the deterministic digitization core."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray


FloatArray = NDArray[np.float64]
IntArray = NDArray[np.int64]


# Step 1. Keep the original pixel coordinates and the starting index of each panel.
@dataclass(frozen=True, slots=True)
class TraceCoordinates:
    """Hold the extracted centerline in zero-based coordinates of the source image."""

    columns_px: IntArray
    rows_px: FloatArray
    panel_starts: tuple[int, ...] = (0,)


# Step 2. Pair each sampled signal with the trace it came from.
@dataclass(frozen=True, slots=True)
class LeadSignal:
    """Represent one digitized EGM lead on a uniform output sampling grid."""

    index: int
    name: str
    time_s: FloatArray
    amplitude_grid: FloatArray
    fs_hz: int
    trace: TraceCoordinates


# Step 3. Store the lead signals together with their geometry and calibration.
@dataclass(frozen=True, slots=True)
class DigitizationResult:
    """Collect the detected layout, image geometry, and all extracted lead signals."""

    source_name: str
    layout_id: str
    image_width: int
    image_height: int
    roi_box: tuple[int, int, int, int]
    leads: tuple[LeadSignal, ...]
    output_fs_hz: int
    effective_pixel_rate_hz: float
    amplitude_unit: str
    calibration_mode: str
    grid_spacing_x_px: float
    grid_detection_confidence: float | None
    grid_spacing_y_px: float
    vertical_grid_detection_confidence: float | None
    amplitude_calibrated: bool
    lead_mv_per_grid: tuple[float | None, ...]
    lead_band_centers_px: tuple[int, ...]
    waveform_box_px: tuple[int, int, int, int]
    panel_rois: tuple[tuple[int, int, int, int], ...] = ()

    def trace_panel_lefts(self) -> tuple[tuple[int, ...], ...]:
        """Return each exported panel's first measured column, one value per lead."""
        starts_by_panel = zip(*(lead.trace.panel_starts for lead in self.leads), strict=True)
        return tuple(tuple(int(lead.trace.columns_px[start])
                           for lead, start in zip(self.leads, starts, strict=True))
                     for starts in starts_by_panel)


# Step 4. Distinguish layout, extraction, and calibration failures.
class DigitizationError(RuntimeError):
    """Base error for deterministic image digitization failures."""


class LeadCountMismatchError(DigitizationError):
    """Raised when supplied lead labels do not match the detected layout."""


class WaveformExtractionError(DigitizationError):
    """Raised when a lead does not contain enough trace points for interpolation."""


class CalibrationError(DigitizationError):
    """Raised when automatic grid or lead-region calibration is not trustworthy."""

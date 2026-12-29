"""Content-driven grid, signal-panel, and lead-band localization for EGM images."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property

import numpy as np
from PIL import Image
from scipy import ndimage, signal

from .models import CalibrationError, LeadCountMismatchError, WaveformExtractionError


_DARK_PIXEL_THRESHOLD = 80
_COMPONENT_PIXEL_THRESHOLD = 160
_GRID_PERIOD_RANGE_PX = (4.0, 40.0)
_GRID_MIN_CONFIDENCE = 5.0
_LONG_LINE_PAGE_FRACTION = 0.50
_PANEL_ENDPOINT_TOLERANCE = 0.02
_PANEL_SEPARATOR_GRIDS = 3.0
_PANEL_MINIMUM_HEIGHT_GRIDS = 8.0
_BAND_WINDOW_GRIDS = 1.5
_BAND_MINIMUM_DISTANCE_GRIDS = 4.0
_BAND_MINIMUM_PROMINENCE = 0.10
_BAND_MINIMUM_SCORE = 0.38
_BAND_MINIMUM_COVERAGE = 0.45
_BAND_MINIMUM_VARIATION_GRIDS = 0.45
_STRAIGHT_LINE_EXCLUSION_GRIDS = 8.0
_SHARED_RUN_WINDOW_GRIDS = 2.0
_SHARED_RUN_MINIMUM_DENSITY = 0.55
_SHARED_RUN_MINIMUM_PANEL_FRACTION = 0.25


@dataclass(frozen=True, slots=True)
class ContentLayout:
    """Describe waveform geometry and rendering parameters measured from image content."""

    roi_box: tuple[int, int, int, int]
    lead_segments: tuple[tuple[int, int], ...]
    lead_centers_px: tuple[int, ...]
    panel_box: tuple[int, int, int, int]
    grid_spacing_x_px: float
    grid_confidence_x: float
    grid_spacing_y_px: float
    grid_confidence_y: float | None
    binarization: str
    min_component_area_px: int | None
    dark_percentile: float | None
    median_window: int | None

    @property
    def lead_count(self) -> int:
        """Return the number of independently detected waveform bands."""

        return len(self.lead_segments)


def _next_power_of_two(value: int) -> int:
    """Return the smallest power of two at least as large as a positive integer."""

    if value <= 0:
        raise ValueError("FFT length input must be positive.")
    return 1 << (value - 1).bit_length()


def _axis_spectral_power(
    gray: np.ndarray,
    axis: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Calculate averaged spatial-frequency power along one image axis."""

    if axis not in {0, 1}:
        raise ValueError("Grid-detection axis must be zero or one.")
    axis_length = gray.shape[axis]
    orthogonal_length = gray.shape[1 - axis]
    if axis_length < 32 or orthogonal_length < 2:
        raise CalibrationError("The image is too small for content-based grid detection.")

    # Step 1. Sample evenly spaced rows or columns across the image.
    indices = np.linspace(
        0,
        orthogonal_length - 1,
        min(256, orthogonal_length),
        dtype=np.int64,
    )
    profiles = gray[indices, :] if axis == 1 else gray[:, indices].T

    # Step 2. Limit the influence of dark traces and remove the mean of each profile.
    darkness = np.minimum(255.0 - profiles, 150.0)
    darkness -= np.mean(darkness, axis=1, keepdims=True)

    # Step 3. Average the power spectra and smooth the result before searching for grid peaks.
    fft_length = _next_power_of_two(axis_length * 4)
    power = np.mean(np.abs(np.fft.rfft(darkness, n=fft_length, axis=1)) ** 2, axis=0)
    return np.fft.rfftfreq(fft_length), ndimage.gaussian_filter1d(power, 1.0)


def _quadratic_peak_period(
    frequencies: np.ndarray,
    power: np.ndarray,
    peak_index: int,
) -> float:
    """Refine one FFT-bin maximum with a bounded logarithmic quadratic estimate."""

    offset = 0.0
    if 0 < peak_index < power.size - 1:
        local = np.log(np.maximum(power[peak_index - 1 : peak_index + 2], np.finfo(float).tiny))
        denominator = local[0] - 2.0 * local[1] + local[2]
        if denominator != 0.0:
            offset = float(np.clip(0.5 * (local[0] - local[2]) / denominator, -0.5, 0.5))
    frequency_step = frequencies[1] - frequencies[0]
    return float(1.0 / ((peak_index + offset) * frequency_step))


def estimate_grid_spacing(
    gray: np.ndarray,
    axis: int,
    *,
    nominal_spacing_px: float | None = None,
) -> tuple[float, float]:
    """Measure a grid period globally or refine it near a content-derived period."""

    frequencies, power = _axis_spectral_power(gray, axis)
    if nominal_spacing_px is None:
        minimum_period, maximum_period = _GRID_PERIOD_RANGE_PX
    else:
        minimum_period = max(_GRID_PERIOD_RANGE_PX[0], nominal_spacing_px * 0.75)
        maximum_period = min(_GRID_PERIOD_RANGE_PX[1], nominal_spacing_px * 1.25)
    candidates = np.flatnonzero(
        (frequencies >= 1.0 / maximum_period)
        & (frequencies <= 1.0 / minimum_period)
    )
    if candidates.size < 3:
        raise CalibrationError("No usable spatial-frequency range exists for grid detection.")
    local_peaks, _properties = signal.find_peaks(power[candidates])
    peak_candidates = candidates[local_peaks] if local_peaks.size else candidates
    peak_index = int(peak_candidates[np.argmax(power[peak_candidates])])
    confidence = float(
        power[peak_index] / max(float(np.median(power[candidates])), np.finfo(float).eps)
    )
    if confidence < _GRID_MIN_CONFIDENCE:
        raise CalibrationError(
            f"Grid periodicity confidence {confidence:.2f} is below {_GRID_MIN_CONFIDENCE:.2f}."
        )
    spacing = _quadratic_peak_period(frequencies, power, peak_index)
    if not minimum_period <= spacing <= maximum_period:
        raise CalibrationError(f"Detected grid spacing {spacing:.3f} px is outside the search range.")
    return spacing, confidence


def _axis_grid_candidates(
    gray: np.ndarray,
    axis: int,
) -> tuple[tuple[float, float], ...]:
    """Return strong nominal-free grid periods ranked by spectral confidence."""

    frequencies, power = _axis_spectral_power(gray, axis)
    minimum_period, maximum_period = _GRID_PERIOD_RANGE_PX
    candidates = np.flatnonzero(
        (frequencies >= 1.0 / maximum_period)
        & (frequencies <= 1.0 / minimum_period)
    )
    local_peaks, _properties = signal.find_peaks(power[candidates])
    peak_indices = candidates[local_peaks] if local_peaks.size else candidates
    band_median = max(float(np.median(power[candidates])), np.finfo(float).eps)
    ranked = sorted(peak_indices, key=lambda index: power[index], reverse=True)[:16]
    return tuple(
        (
            _quadratic_peak_period(frequencies, power, int(index)),
            float(power[index] / band_median),
        )
        for index in ranked
        if power[index] / band_median >= _GRID_MIN_CONFIDENCE
    )


def estimate_grid_geometry(gray: np.ndarray) -> tuple[float, float, float, float]:
    """Select the strongest spatial period supported on both image axes."""

    horizontal = _axis_grid_candidates(gray, axis=1)
    vertical = _axis_grid_candidates(gray, axis=0)
    pairs = []
    for spacing_x, confidence_x in horizontal:
        for spacing_y, confidence_y in vertical:
            ratio = spacing_y / spacing_x
            if not 0.70 <= ratio <= 1.30:
                continue
            agreement = 1.0 + abs(float(np.log(ratio)))
            score = np.sqrt(confidence_x * confidence_y) / agreement
            pairs.append((score, spacing_x, confidence_x, spacing_y, confidence_y))
    if not pairs:
        spacing_x, confidence_x = estimate_grid_spacing(gray, axis=1)
        spacing_y, confidence_y = estimate_grid_spacing(
            gray,
            axis=0,
            nominal_spacing_px=spacing_x,
        )
        return spacing_x, confidence_x, spacing_y, confidence_y
    maximum_score = max(pair[0] for pair in pairs)
    strong_pairs = tuple(pair for pair in pairs if pair[0] >= 0.75 * maximum_score)
    selected = min(
        strong_pairs,
        key=lambda pair: pair[1] + pair[3],
    )
    harmonic_fundamentals = []
    for candidate in strong_pairs:
        ratio_x = candidate[1] / selected[1]
        ratio_y = candidate[3] / selected[3]
        harmonic = round((ratio_x + ratio_y) / 2.0)
        if harmonic not in {2, 3, 4}:
            continue
        if abs(ratio_x - harmonic) > 0.08 * harmonic:
            continue
        if abs(ratio_y - harmonic) > 0.08 * harmonic:
            continue
        if candidate[0] >= selected[0]:
            harmonic_fundamentals.append(candidate)
    if harmonic_fundamentals:
        selected = max(harmonic_fundamentals, key=lambda pair: pair[0])
    _score, spacing_x, confidence_x, spacing_y, confidence_y = selected
    return spacing_x, confidence_x, spacing_y, confidence_y


def _remove_close_spurious_lane(
    centers: list[int],
    scores: list[float],
) -> tuple[int, ...]:
    """Reject a weak fifth peak when it sits too close to a stronger lead."""

    if len(centers) != 5:
        return tuple(centers)
    gaps = np.diff(np.asarray(centers, dtype=np.float64))
    closest_index = int(np.argmin(gaps))
    other_gaps = np.delete(gaps, closest_index)
    if gaps[closest_index] >= 0.60 * float(np.median(other_gaps)):
        return tuple(centers)
    first, second = closest_index, closest_index + 1
    weaker = first if scores[first] < scores[second] else second
    if scores[weaker] >= 0.75 * scores[second if weaker == first else first]:
        return tuple(centers)
    return tuple(center for index, center in enumerate(centers) if index != weaker)


def _longest_dark_run(row: np.ndarray) -> tuple[int, int] | None:
    """Return the longest half-open run of near-black pixels in one row."""

    columns = np.flatnonzero(row <= _DARK_PIXEL_THRESHOLD)
    if columns.size == 0:
        return None
    breaks = np.flatnonzero(np.diff(columns) > 1)
    starts = np.concatenate(([0], breaks + 1))
    stops = np.concatenate((breaks + 1, [columns.size]))
    winner = int(np.argmax(stops - starts))
    selected = columns[starts[winner] : stops[winner]]
    return int(selected[0]), int(selected[-1]) + 1


def _long_horizontal_lines(gray: np.ndarray) -> tuple[tuple[int, int, int], ...]:
    """Find grouped rows containing a dark run across at least half the image width."""

    candidates = []
    for row_index in range(gray.shape[0]):
        run = _longest_dark_run(gray[row_index])
        if run is not None and run[1] - run[0] >= gray.shape[1] * _LONG_LINE_PAGE_FRACTION:
            candidates.append((row_index, *run))
    groups: list[list[tuple[int, int, int]]] = []
    for candidate in candidates:
        if not groups or candidate[0] > groups[-1][-1][0] + 1:
            groups.append([candidate])
        else:
            groups[-1].append(candidate)
    return tuple(
        (
            group[len(group) // 2][0],
            int(np.median([item[1] for item in group])),
            int(np.median([item[2] for item in group])),
        )
        for group in groups
    )


def _signal_panel(
    gray: np.ndarray,
    grid_spacing_px: float,
    horizontal_lines: tuple[tuple[int, int, int], ...],
) -> tuple[int, int, int, int]:
    """Select the lowest bordered signal panel or the full image when no panel exists."""

    maximum_gap = max(6, round(_PANEL_SEPARATOR_GRIDS * grid_spacing_px))
    tolerance = gray.shape[1] * _PANEL_ENDPOINT_TOLERANCE
    lower_tops = []
    for previous, current in zip(horizontal_lines, horizontal_lines[1:], strict=False):
        if current[0] - previous[0] > maximum_gap:
            continue
        if abs(current[1] - previous[1]) > tolerance:
            continue
        if abs(current[2] - previous[2]) > tolerance:
            continue
        lower_tops.append(current)
    if not lower_tops:
        return 0, 0, gray.shape[1], gray.shape[0]
    panel_top, panel_left, panel_right = lower_tops[-1]
    matching_bottoms = [
        line
        for line in horizontal_lines
        if line[0] > panel_top + _PANEL_MINIMUM_HEIGHT_GRIDS * grid_spacing_px
        and abs(line[1] - panel_left) <= tolerance
        and abs(line[2] - panel_right) <= tolerance
    ]
    if not matching_bottoms:
        return 0, 0, gray.shape[1], gray.shape[0]
    panel_bottom = matching_bottoms[-1][0]
    return panel_left, panel_top, panel_right, panel_bottom


def _block_occupancy(dark: np.ndarray) -> np.ndarray:
    """Compress columns into blocks while preserving whether each row contains dark ink."""

    block_count = min(256, dark.shape[1])
    edges = np.linspace(0, dark.shape[1], block_count + 1, dtype=np.int64)
    occupancy = np.zeros((dark.shape[0], block_count), dtype=bool)
    for index, (left, right) in enumerate(zip(edges[:-1], edges[1:], strict=True)):
        occupancy[:, index] = np.any(dark[:, left:right], axis=1)
    return occupancy


def _is_quantized_rendering(gray: np.ndarray) -> bool:
    """Identify hard-edged exports by the mass carried by their dominant gray levels."""

    _levels, counts = np.unique(gray.astype(np.uint8), return_counts=True)
    dominant_count = int(np.sum(np.sort(counts)[-min(4, counts.size) :]))
    return dominant_count / gray.size >= 0.98


def _lead_centers(
    gray: np.ndarray,
    panel: tuple[int, int, int, int],
    grid_spacing_px: float,
    horizontal_lines: tuple[tuple[int, int, int], ...],
    *,
    quantized: bool | None = None,
) -> tuple[int, ...]:
    """Detect non-flat horizontally sustained waveform lanes inside a signal panel."""

    left, top, right, bottom = panel

    # Step 1. Exclude the panel margins so labels and borders have less influence.
    inner_left = left + round((right - left) * 0.18)
    inner_right = right - round((right - left) * 0.04)
    content = gray[top:bottom, inner_left:inner_right]
    dark = content <= _DARK_PIXEL_THRESHOLD

    # Step 2. Record which horizontal blocks contain ink on each row.
    occupancy = _block_occupancy(dark)
    if quantized is None:
        quantized = _is_quantized_rendering(gray)

    # Step 3. Allow for vertical movement of the trace when scoring horizontal coverage.
    window_factor = _BAND_WINDOW_GRIDS if top == 0 and quantized else 2.0
    window = max(5, round(window_factor * grid_spacing_px))
    expanded = ndimage.maximum_filter1d(occupancy, size=window, axis=0)
    score = np.mean(expanded, axis=1)

    # Step 4. Find distinct peaks in the row scores.
    peaks, _properties = signal.find_peaks(
        score,
        distance=max(8, round(_BAND_MINIMUM_DISTANCE_GRIDS * grid_spacing_px)),
        prominence=_BAND_MINIMUM_PROMINENCE,
    )

    # Step 5. Reject peaks near straight lines or without enough coverage and vertical variation.
    line_rows = tuple(line[0] for line in horizontal_lines)
    half_band = max(4, round(5.0 * grid_spacing_px))
    minimum_score = 0.30 if panel[1] > 0 else _BAND_MINIMUM_SCORE
    centers = []
    center_scores = []
    for peak in peaks:
        absolute_peak = top + int(peak)
        if any(
            abs(absolute_peak - row) <= _STRAIGHT_LINE_EXCLUSION_GRIDS * grid_spacing_px
            for row in line_rows
        ):
            continue
        band_top = max(0, int(peak) - half_band)
        band_bottom = min(content.shape[0], int(peak) + half_band + 1)
        band = dark[band_top:band_bottom]
        counts = np.sum(band, axis=0, dtype=np.int64)
        columns = np.flatnonzero(counts)
        coverage = float(columns.size / max(1, content.shape[1]))
        if columns.size == 0:
            continue
        cumulative = np.cumsum(band[:, columns], axis=0, dtype=np.uint16)
        ranks = counts[columns] // 2
        rows = np.argmax(cumulative > ranks[np.newaxis, :], axis=0).astype(float)
        variation = float(np.ptp(ndimage.median_filter(rows, size=3)))
        if score[peak] < minimum_score:
            continue
        if coverage < _BAND_MINIMUM_COVERAGE:
            continue
        if variation < grid_spacing_px * _BAND_MINIMUM_VARIATION_GRIDS:
            continue
        centers.append(absolute_peak)
        center_scores.append(float(score[peak]))
    if not centers:
        raise WaveformExtractionError("No horizontally sustained waveform bands were detected.")
    if quantized:
        return _remove_close_spurious_lane(centers, center_scores)
    return tuple(centers)


def _provisional_edges(
    centers: tuple[int, ...],
    panel: tuple[int, int, int, int],
    grid_spacing_px: float,
) -> tuple[int, ...]:
    """Build broad provisional bands around detected centers for horizontal-run detection."""

    gaps = np.diff(np.asarray(centers, dtype=np.float64))
    typical_gap = float(np.median(gaps)) if gaps.size else grid_spacing_px * 12.0
    first_gap = float(gaps[0]) if gaps.size else typical_gap
    last_gap = float(gaps[-1]) if gaps.size else typical_gap
    top = max(panel[1] + 1, round(centers[0] - 0.55 * first_gap))
    bottom = min(panel[3], round(centers[-1] + 0.55 * last_gap))
    internal = tuple(
        round((first + second) / 2.0)
        for first, second in zip(centers, centers[1:], strict=False)
    )
    return top, *internal, bottom


def _shared_waveform_run(
    gray: np.ndarray,
    panel: tuple[int, int, int, int],
    provisional_edges: tuple[int, ...],
    grid_spacing_px: float,
) -> tuple[int, int]:
    """Find the longest dense horizontal run shared by at least half the lead bands."""

    panel_left, _panel_top, panel_right, _panel_bottom = panel
    roi_top, roi_bottom = provisional_edges[0], provisional_edges[-1]
    dark = gray[roi_top:roi_bottom, panel_left:panel_right] <= _DARK_PIXEL_THRESHOLD
    presence = []
    for start, stop in zip(provisional_edges[:-1], provisional_edges[1:], strict=True):
        presence.append(np.any(dark[start - roi_top : stop - roi_top], axis=0))
    shared = np.sum(np.stack(presence), axis=0) >= max(1, int(np.ceil(len(presence) * 0.5)))
    window = max(8, round(_SHARED_RUN_WINDOW_GRIDS * grid_spacing_px))
    density = np.convolve(shared.astype(np.float64), np.ones(window) / window, mode="same")
    labels, count = ndimage.label(density >= _SHARED_RUN_MINIMUM_DENSITY)
    candidates = []
    for index in range(1, count + 1):
        columns = np.flatnonzero(labels == index)
        if columns.size == 0:
            continue
        start = max(0, int(columns[0]) - window // 2)
        stop = min(dark.shape[1], int(columns[-1]) + 1 + window // 2)
        if stop - start >= (panel_right - panel_left) * _SHARED_RUN_MINIMUM_PANEL_FRACTION:
            candidates.append((start, stop))
    if not candidates:
        raise WaveformExtractionError("No shared sustained waveform interval was detected.")
    start, stop = max(candidates, key=lambda bounds: bounds[1] - bounds[0])
    return panel_left + start, panel_left + stop


def _valley_edges(
    gray: np.ndarray,
    centers: tuple[int, ...],
    roi_left: int,
    roi_right: int,
) -> tuple[int, ...]:
    """Place provisional lead boundaries in low-density valleys between lanes."""

    row_counts = np.sum(
        gray[:, roi_left:roi_right] <= _DARK_PIXEL_THRESHOLD,
        axis=1,
        dtype=np.int64,
    ).astype(np.float64)
    row_counts = ndimage.gaussian_filter1d(row_counts, 1.0)
    edges = []
    for first, second in zip(centers, centers[1:], strict=False):
        gap = second - first
        search_top = round(first + 0.15 * gap)
        search_bottom = round(second - 0.15 * gap)
        values = row_counts[search_top:search_bottom]
        minimum = float(np.min(values))
        cutoff = minimum + 0.08 * max(1.0, float(np.median(values)) - minimum)
        positions = np.flatnonzero(values <= cutoff)
        groups = np.split(positions, np.flatnonzero(np.diff(positions) > 1) + 1)
        midpoint = (first + second) / 2.0
        selected = min(
            (group for group in groups if group.size),
            key=lambda group: abs(search_top + float(np.mean(group)) - midpoint),
        )
        edges.append(round(search_top + float(np.mean(selected))))
    return tuple(edges)


def _component_envelope(
    gray: np.ndarray,
    center: int,
    provisional_top: int,
    provisional_bottom: int,
    roi_left: int,
    roi_right: int,
    grid_spacing_px: float,
) -> tuple[int, int]:
    """Measure one lead's vertical envelope from its horizontally spanning component."""

    band = gray[provisional_top:provisional_bottom, roi_left:roi_right]
    dark = band <= _COMPONENT_PIXEL_THRESHOLD
    margin = max(1, round(grid_spacing_px))
    if dark.shape[1] > 2 * margin:
        dark[:, :margin] = False
        dark[:, -margin:] = False
    labels, count = ndimage.label(dark, np.ones((3, 3), dtype=np.uint8))
    objects = ndimage.find_objects(labels)
    sizes = np.bincount(labels.ravel())
    candidates = []
    maximum_center_distance = max(
        grid_spacing_px * 4.0,
        (provisional_bottom - provisional_top) * 0.60,
    )
    for index in range(1, count + 1):
        slices = objects[index - 1]
        if slices is None:
            continue
        row_slice, column_slice = slices
        width = column_slice.stop - column_slice.start
        height = row_slice.stop - row_slice.start
        absolute_center = provisional_top + (row_slice.start + row_slice.stop) / 2.0
        if width < (roi_right - roi_left) * 0.20:
            continue
        if height < grid_spacing_px * 0.45:
            continue
        if abs(absolute_center - center) > maximum_center_distance:
            continue
        candidates.append(
            (
                int(sizes[index]),
                width,
                provisional_top + row_slice.start,
                provisional_top + row_slice.stop,
            )
        )
    if not candidates:
        return provisional_top, provisional_bottom
    _area, _width, top, bottom = max(candidates, key=lambda item: (item[0], item[1]))
    return top, bottom


def _quantized_component_envelopes(
    gray: np.ndarray,
    centers: tuple[int, ...],
    panel: tuple[int, int, int, int],
    roi_left: int,
    roi_right: int,
    grid_spacing_px: float,
) -> tuple[tuple[int, int], ...] | None:
    """Match full-width connected traces to lead centers in hard-edged PNG exports."""

    panel_top, panel_bottom = panel[1], panel[3]
    section = gray[panel_top:panel_bottom, roi_left:roi_right]
    foreground = section == np.min(gray)
    labels, count = ndimage.label(foreground, np.ones((3, 3), dtype=np.uint8))
    objects = ndimage.find_objects(labels)
    sizes = np.bincount(labels.ravel())
    minimum_area = max(
        20,
        round(grid_spacing_px**2 * (1.48 + grid_spacing_px / 13.0)),
    )
    candidates = []
    for index in range(1, count + 1):
        slices = objects[index - 1]
        if slices is None or sizes[index] < minimum_area:
            continue
        row_slice, column_slice = slices
        width = column_slice.stop - column_slice.start
        if width < (roi_right - roi_left) * 0.35:
            continue
        component_rows = np.nonzero(labels[row_slice, column_slice] == index)[0]
        median_row = panel_top + row_slice.start + float(np.median(component_rows))
        candidates.append(
            (
                median_row,
                panel_top + row_slice.start,
                panel_top + row_slice.stop,
            )
        )
    if len(candidates) < len(centers):
        return None
    available = list(candidates)
    selected = []
    for center in centers:
        winner = min(
            range(len(available)),
            key=lambda candidate_index: abs(available[candidate_index][0] - center),
        )
        median_row, top, bottom = available.pop(winner)
        if abs(median_row - center) > 4.0 * grid_spacing_px:
            return None
        selected.append((top, bottom))
    if any(
        first[0] >= second[0]
        for first, second in zip(selected, selected[1:], strict=False)
    ):
        return None
    return tuple(selected)


def _lead_segments(
    gray: np.ndarray,
    centers: tuple[int, ...],
    panel: tuple[int, int, int, int],
    roi_left: int,
    roi_right: int,
    grid_spacing_px: float,
    *,
    quantized: bool,
    provisional_edges: tuple[int, ...],
) -> tuple[tuple[int, int], ...]:
    """Measure final lead bands from density valleys and waveform-component envelopes."""

    if panel[1] > 0:
        provisional_edges = (panel[1] + 1, *provisional_edges[1:-1], panel[3] - 1)
    valleys = _valley_edges(gray, centers, roi_left, roi_right)
    component_envelopes = (
        _quantized_component_envelopes(
            gray,
            centers,
            panel,
            roi_left,
            roi_right,
            grid_spacing_px,
        )
        if quantized
        else None
    )
    if component_envelopes is not None:
        envelopes = list(component_envelopes)
    else:
        envelopes = []
        for index, center in enumerate(centers):
            search_top = provisional_edges[0] if index == 0 else valleys[index - 1]
            search_bottom = (
                provisional_edges[-1] if index == len(centers) - 1 else valleys[index]
            )
            envelope = _component_envelope(
                gray,
                center,
                search_top,
                search_bottom,
                roi_left,
                roi_right,
                grid_spacing_px,
            )
            envelopes.append(envelope)
    internal_edges = []
    for first, second, valley in zip(
        envelopes,
        envelopes[1:],
        valleys,
        strict=False,
    ):
        component_midpoint = round((first[1] + second[0]) / 2.0)
        component_gap = second[0] - first[1]
        use_valley = (
            component_gap > 4.0 * grid_spacing_px
            and first[1] <= valley <= second[0]
        )
        valley_boundary = min(second[0], valley + 1)
        internal_edges.append(valley_boundary if use_valley else component_midpoint)
    first_top = max(panel[1] + 1, round(envelopes[0][0] - grid_spacing_px))
    last_bottom = min(panel[3], round(envelopes[-1][1] + grid_spacing_px))
    if len(centers) == 2 and panel[1] > 0:
        neighbor_gap = centers[1] - centers[0]
        last_bottom = min(last_bottom, round(centers[-1] + 0.35 * neighbor_gap))
    edges = first_top, *tuple(internal_edges), last_bottom
    return tuple(zip(edges[:-1], edges[1:], strict=True))


def _rendering_parameters(
    quantized: bool,
    grid_spacing_px: float,
) -> tuple[str, int | None, float | None, int | None]:
    """Choose global extraction parameters from source quantization rather than dimensions."""

    if quantized:
        minimum_area = max(
            20,
            round(grid_spacing_px**2 * (1.48 + grid_spacing_px / 13.0)),
        )
        return "minimum", minimum_area, None, None
    return "percentile", None, 3.85, 3


class PageGeometry:
    """Share measurements only within one analysis of an immutable source page."""

    def __init__(self, image: Image.Image):
        if not isinstance(image, Image.Image):
            raise TypeError("image must be a PIL.Image.Image instance.")
        self.image = image
        self._layout: ContentLayout | None = None

    @cached_property
    def gray(self) -> np.ndarray:
        return np.asarray(self.image.convert("L"), dtype=np.float64)

    @cached_property
    def grid(self) -> tuple[float, float, float, float]:
        return estimate_grid_geometry(self.gray)

    @cached_property
    def lines(self) -> tuple[tuple[int, int, int], ...]:
        return _long_horizontal_lines(self.gray)

    @cached_property
    def panel(self) -> tuple[int, int, int, int]:
        return _signal_panel(self.gray, self.grid[0], self.lines)

    @cached_property
    def quantized(self) -> bool:
        return _is_quantized_rendering(self.gray)

    def locate(self, expected_lead_count: int | None = None) -> ContentLayout:
        """Only the default panel can be shared with reference localization."""
        if expected_lead_count is not None and not 1 <= expected_lead_count <= 16:
            raise ValueError("expected_lead_count must be between 1 and 16, or None.")
        if self._layout is None:
            self._layout = _locate_within_panel(self, self.panel, expected_lead_count)
        elif expected_lead_count is not None and self._layout.lead_count != expected_lead_count:
            raise LeadCountMismatchError(
                f"Image content contains {self._layout.lead_count} leads, but {expected_lead_count} were expected."
            )
        return self._layout


def locate_content(
    image: Image.Image,
    *,
    expected_lead_count: int | None = None,
) -> ContentLayout:
    """Locate grid, panel, waveform interval, and lead bands without size profiles."""
    return PageGeometry(image).locate(expected_lead_count)


def _locate_within_panel(
    page: PageGeometry,
    panel: tuple[int, int, int, int],
    expected_lead_count: int | None,
    *,
    measured_centers: tuple[int, ...] | None = None,
) -> ContentLayout:
    # Step 1. Read the page grid and use its spacing to size the search windows.
    gray = page.gray
    grid_x, confidence_x, global_grid_y, global_confidence_y = page.grid

    # Step 2. Locate the lead centers unless the panel already has measured centers.
    centers = measured_centers
    if centers is None:
        centers = _lead_centers(gray, panel, grid_x, page.lines, quantized=page.quantized)
    if expected_lead_count is not None and len(centers) != expected_lead_count:
        raise LeadCountMismatchError(
            f"Image content contains {len(centers)} leads, but {expected_lead_count} were expected."
        )

    # Step 3. Use temporary lead bands to find the shared horizontal span of the traces.
    provisional = _provisional_edges(centers, panel, grid_x)
    roi_left, roi_right = _shared_waveform_run(gray, panel, provisional, grid_x)

    # Step 4. Refine the upper and lower boundaries of each lead within that span.
    absolute_segments = _lead_segments(
        gray,
        centers,
        panel,
        roi_left,
        roi_right,
        grid_x,
        quantized=page.quantized,
        provisional_edges=provisional,
    )
    roi_top = min(segment[0] for segment in absolute_segments)
    roi_bottom = max(segment[1] for segment in absolute_segments)
    roi_box = roi_left, roi_top, roi_right, roi_bottom

    # Step 5. Measure vertical grid spacing inside the waveform region and fall back to the page estimate if needed.
    roi_gray = gray[roi_top:roi_bottom, roi_left:roi_right]
    try:
        grid_y, confidence_y = estimate_grid_spacing(
            roi_gray,
            axis=0,
            nominal_spacing_px=grid_x,
        )
    except CalibrationError:
        grid_y = global_grid_y
        confidence_y = global_confidence_y

    # Step 6. Choose the trace extraction settings and express the bands relative to the waveform region.
    mode, minimum_area, percentile, median_window = _rendering_parameters(page.quantized, grid_x)
    return ContentLayout(
        roi_box=roi_box,
        lead_segments=tuple(
            (top - roi_top, bottom - roi_top) for top, bottom in absolute_segments
        ),
        lead_centers_px=centers,
        panel_box=panel,
        grid_spacing_x_px=grid_x,
        grid_confidence_x=confidence_x,
        grid_spacing_y_px=grid_y,
        grid_confidence_y=confidence_y,
        binarization=mode,
        min_component_area_px=minimum_area,
        dark_percentile=percentile,
        median_window=median_window,
    )


def locate_reference_region(image: Image.Image) -> tuple[int, int, int, int]:
    """Locate the label-and-calibration area beside or above detected waveform content."""
    return reference_region(PageGeometry(image))


def reference_region(page: PageGeometry) -> tuple[int, int, int, int]:
    image = page.image
    grid_x = page.grid[0]
    horizontal_lines = page.lines
    panel_left, panel_top, panel_right, _panel_bottom = page.panel
    if panel_top > 0:
        tolerance = image.width * _PANEL_ENDPOINT_TOLERANCE
        separator_pairs = tuple(
            (previous, current)
            for previous, current in zip(horizontal_lines, horizontal_lines[1:], strict=False)
            if current[0] <= panel_top
            and current[0] - previous[0] <= _PANEL_SEPARATOR_GRIDS * grid_x
            and abs(current[1] - previous[1]) <= tolerance
            and abs(current[2] - previous[2]) <= tolerance
        )
        reference_separator = separator_pairs[0][1] if separator_pairs else None
        if reference_separator is not None:
            panel_left, panel_right = reference_separator[1], reference_separator[2]
        reference_bottom = (
            min(image.height, round(reference_separator[0] + grid_x))
            if reference_separator is not None
            else min(image.height, round(panel_top + grid_x))
        )
        matching_lines = tuple(
            line
            for line in horizontal_lines
            if line[0] < reference_bottom
            and abs(line[1] - panel_left) <= tolerance
            and abs(line[2] - panel_right) <= tolerance
        )
        reference_top = (
            max(0, round(min(line[0] for line in matching_lines) - 3.0 * grid_x))
            if matching_lines
            else 0
        )
        divider_lines = tuple(
            line
            for line in horizontal_lines
            if reference_top < line[0] < reference_bottom
            and line[1] > panel_left + 8.0 * grid_x
        )
        reference_right = (
            min(panel_right, round(max(line[1] for line in divider_lines) + 2.0 * grid_x))
            if divider_lines
            else panel_right
        )
        reference_left = min(line[1] for line in horizontal_lines)
        return reference_left, reference_top, reference_right, reference_bottom
    layout = page.locate()
    if layout.roi_box[0] > image.width * 0.10:
        reference_right = min(
            image.width,
            round(layout.roi_box[0] + 12.0 * layout.grid_spacing_x_px),
        )
        return 0, 0, reference_right, image.height
    return 0, 0, image.width, image.height

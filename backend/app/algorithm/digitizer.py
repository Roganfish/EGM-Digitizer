"""Content-driven EGM centerline extraction and uniform signal interpolation."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

import numpy as np
from PIL import Image
from scipy import ndimage
from scipy.interpolate import PchipInterpolator

from .config import AMPLITUDE_UNIT, OUTPUT_FS_HZ, SECONDS_PER_SMALL_GRID
from .content_locator import ContentLayout, PageGeometry
from .models import (
    DigitizationResult,
    LeadCountMismatchError,
    LeadSignal,
    TraceCoordinates,
    WaveformExtractionError,
)


_STRAIGHT_LINE_MINIMUM_COVERAGE = 0.95
_TRACE_GAP_LIMIT_GRIDS = 0.50
_VERTICAL_EDGE_MINIMUM_COVERAGE = 0.25
_SOLID_PANEL_EDGE_MINIMUM_COVERAGE = 0.90
_EDGE_SEARCH_GRIDS = 1.25
_EDGE_CLUSTER_GAP_GRIDS = 0.15
_EDGE_ALIGNMENT_GRIDS = 0.25
_DASH_MINIMUM_REPEATS = 6
_DASH_MINIMUM_VERTICAL_SPAN = 0.70
_DASH_DARK_GRAY = 80
_DASH_ANTIALIAS_GRAY = 160
_PNG_ENDPOINT_SHORTFALL_GRIDS = 2.0


def _remove_small_components(mask: np.ndarray, minimum_area: int) -> np.ndarray:
    """Remove eight-connected components below a measured scale-relative area."""

    labels, component_count = ndimage.label(
        mask,
        structure=np.ones((3, 3), dtype=np.uint8),
    )
    if component_count == 0:
        return np.zeros_like(mask, dtype=bool)
    component_sizes = np.bincount(labels.ravel())
    keep = component_sizes >= minimum_area
    keep[0] = False
    return keep[labels]


def _binarize(gray_roi: np.ndarray, layout: ContentLayout) -> np.ndarray:
    """Apply the extraction threshold selected from source rendering characteristics."""

    if layout.binarization == "minimum":
        if layout.min_component_area_px is None:
            raise ValueError("Content layout lacks a component-area limit.")
        return _remove_small_components(
            gray_roi == np.min(gray_roi),
            layout.min_component_area_px,
        )
    if layout.dark_percentile is None:
        raise ValueError("Content layout lacks a dark percentile.")
    threshold = np.percentile(gray_roi, layout.dark_percentile)
    return gray_roi <= threshold


def _column_medians(segment: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Return valid columns and the median foreground row in each column."""

    counts = np.sum(segment, axis=0, dtype=np.int64)
    columns = np.flatnonzero(counts).astype(np.int64)
    if columns.size == 0:
        return columns, np.empty(0, dtype=np.float64)
    foreground = segment[:, columns]
    cumulative_dtype = np.uint16 if segment.shape[0] < 65535 else np.uint32
    cumulative = np.cumsum(foreground, axis=0, dtype=cumulative_dtype)
    column_counts = counts[columns]
    lower_rank = (column_counts - 1) // 2
    upper_rank = column_counts // 2
    lower_rows = np.argmax(cumulative > lower_rank[np.newaxis, :], axis=0)
    upper_rows = np.argmax(cumulative > upper_rank[np.newaxis, :], axis=0)
    rows = (lower_rows.astype(np.float64) + upper_rows.astype(np.float64)) / 2.0
    return columns, rows


def _primary_trace_run(
    segment: np.ndarray,
    grid_spacing_px: float,
) -> tuple[np.ndarray, int]:
    """Discard panel rules and isolate the longest horizontally continuous trace run."""

    cleaned = segment.copy()
    row_coverage = np.mean(cleaned, axis=1)
    edge_depth = min(
        cleaned.shape[0] // 2,
        max(2, round(grid_spacing_px * 0.25)),
    )
    edge_rows = np.zeros(cleaned.shape[0], dtype=bool)
    edge_rows[:edge_depth] = True
    edge_rows[-edge_depth:] = True
    frame_rows = edge_rows & (row_coverage >= _STRAIGHT_LINE_MINIMUM_COVERAGE)
    cleaned[frame_rows, :] = False
    columns = np.flatnonzero(np.any(cleaned, axis=0))
    if columns.size < 2:
        return cleaned, 0
    maximum_gap = max(3, round(grid_spacing_px * _TRACE_GAP_LIMIT_GRIDS))
    breaks = np.flatnonzero(np.diff(columns) > maximum_gap)
    groups = tuple(
        group
        for group in np.split(columns, breaks + 1)
        if group.size >= 2
    )
    if not groups:
        return cleaned, 0
    primary = max(
        groups,
        key=lambda group: (int(group[-1] - group[0]), int(group.size)),
    )
    start = int(primary[0])
    stop = int(primary[-1]) + 1
    return cleaned[:, start:stop], start


def _edge_rule_candidate(
    occupancy: np.ndarray,
    grid_spacing_px: float,
    side: str,
) -> int | None:
    """Locate a vertical rule connected to one end of a preliminary PDF trace."""

    if side not in {"left", "right"}:
        raise ValueError("Trace edge side must be 'left' or 'right'.")
    search_width = min(
        occupancy.size,
        max(3, round(grid_spacing_px * _EDGE_SEARCH_GRIDS)),
    )
    search_offset = 0 if side == "left" else occupancy.size - search_width
    positions = np.flatnonzero(
        occupancy[search_offset : search_offset + search_width]
        >= _VERTICAL_EDGE_MINIMUM_COVERAGE
    )
    if positions.size == 0:
        return None
    positions += search_offset
    maximum_gap = max(2, round(grid_spacing_px * _EDGE_CLUSTER_GAP_GRIDS))
    if side == "left":
        if positions[0] != 0 or occupancy[0] < _SOLID_PANEL_EDGE_MINIMUM_COVERAGE:
            return None
        cluster_stop = 1
        while (
            cluster_stop < positions.size
            and positions[cluster_stop] - positions[cluster_stop - 1] <= maximum_gap
        ):
            cluster_stop += 1
        return int(positions[cluster_stop - 1]) + 1
    if positions[-1] != occupancy.size - 1:
        return None
    cluster_start = positions.size - 1
    while (
        cluster_start > 0
        and positions[cluster_start] - positions[cluster_start - 1] <= maximum_gap
    ):
        cluster_start -= 1
    return int(positions[cluster_start])


def _aligned_edge(candidates: Sequence[int | None], grid_spacing_px: float) -> int | None:
    """Return one consensus edge only when every PDF lead supports the same position."""

    if not candidates or any(candidate is None for candidate in candidates):
        return None
    values = np.asarray(candidates, dtype=np.float64)
    if float(np.ptp(values)) > grid_spacing_px * _EDGE_ALIGNMENT_GRIDS:
        return None
    return round(float(np.median(values)))


def _is_dashed_rule(column: np.ndarray, grid_y: float) -> bool:
    """Identify a regularly dashed marker crossing the waveform lanes."""
    if np.count_nonzero(column) < 0.12 * column.size:
        return False
    edges = np.flatnonzero(np.diff(column, prepend=False, append=False))
    starts = edges[::2]
    if starts.size < _DASH_MINIMUM_REPEATS:
        return False
    if edges[-1] - starts[0] < column.size * _DASH_MINIMUM_VERTICAL_SPAN:
        return False
    distances = np.diff(starts)
    period = float(np.median(distances))
    if not 0.5 * grid_y <= period <= 2.5 * grid_y:
        return False
    lengths = edges[1::2] - starts
    regular = np.abs(distances - period) <= max(2.0, 0.15 * period)
    dash_lengths = (lengths >= 0.15 * period) & (lengths <= 0.85 * period)
    return bool(np.mean(regular) >= 0.75 and np.mean(dash_lengths) >= 0.75)


def _bordered_panel_trace_bounds(
    runs: Sequence[tuple[np.ndarray, int]],
    grid_spacing_px: float,
) -> tuple[tuple[int, int], ...]:
    """Trim connected endpoint rules only when all bordered-PDF leads agree."""

    preliminary = []
    left_candidates = []
    right_candidates = []
    for trace_segment, column_offset in runs:
        trace_stop = column_offset + trace_segment.shape[1]
        preliminary.append((column_offset, trace_stop))
        occupancy = np.mean(trace_segment, axis=0)
        left = _edge_rule_candidate(occupancy, grid_spacing_px, "left")
        right = _edge_rule_candidate(occupancy, grid_spacing_px, "right")
        left_candidates.append(None if left is None else column_offset + left)
        right_candidates.append(None if right is None else column_offset + right)
    shared_left = _aligned_edge(left_candidates, grid_spacing_px)
    shared_right = _aligned_edge(right_candidates, grid_spacing_px)
    bounds = []
    for start, stop in preliminary:
        trimmed_start = max(start, shared_left) if shared_left is not None else start
        trimmed_stop = min(stop, shared_right) if shared_right is not None else stop
        bounds.append(
            (trimmed_start, trimmed_stop)
            if trimmed_stop - trimmed_start >= 2
            else (start, stop)
        )
    return tuple(bounds)


def _moving_median_three(values: np.ndarray) -> np.ndarray:
    """Apply a centered three-point moving median with shortened endpoints."""

    if values.size < 2:
        return values.copy()
    smoothed = values.copy()
    smoothed[0] = np.median(values[:2])
    smoothed[-1] = np.median(values[-2:])
    if values.size > 2:
        windows = np.lib.stride_tricks.sliding_window_view(values, 3)
        smoothed[1:-1] = np.median(windows, axis=1)
    return smoothed


def _uniform_time_axis(end_time_s: float) -> np.ndarray:
    """Build a zero-based output time grid at the configured sampling rate."""

    sample_count = int(np.floor(end_time_s * OUTPUT_FS_HZ + 1e-12)) + 1
    return np.arange(sample_count, dtype=np.float64) / OUTPUT_FS_HZ


def _pdf_leadin_start(roi, result, traces, stroke_at, *, allow_marker_edge: bool = False) -> int | None:
    """Find a shared start where a printed dash separates a flat lead-in from the signal."""
    left = result.roi_box[0]
    first = min(columns[0] for columns, _ in traces)
    grid = result.grid_spacing_x_px
    minimum_prefix = round(2 * grid)
    first_motion = roi.shape[1] + left
    levels = []
    for columns, rows in traces:
        smooth = ndimage.median_filter(rows, size=3, mode="mirror")
        levels.append(smooth)
        varying = np.flatnonzero(np.maximum.accumulate(smooth) - np.minimum.accumulate(smooth) > 2)
        if varying.size:
            first_motion = min(first_motion, int(columns[varying[0]]))
    if first_motion - first < minimum_prefix:
        return None
    # A recording-start marker lies near the transition from a flat trace to waveform ink.
    start = max(0, int(first) - left + minimum_prefix, first_motion - left - minimum_prefix)
    stop = min(roi.shape[1], first_motion - left + round(grid / 2) + 1)
    dark = np.count_nonzero(roi[:, start:stop] <= _DASH_DARK_GRAY, axis=0)
    for column in np.flatnonzero(dark >= .12 * roi.shape[0]) + start:
        rule = stroke_at(int(column))
        if rule is None:
            continue
        window_stop = rule[1] + max(2, round(grid / 2))
        prefix_end = rule[0] - 2
        leading_rows = [rows[columns < prefix_end] for (columns, _), rows in zip(traces, levels, strict=True)]
        if allow_marker_edge and any(rows.size and np.ptp(rows) <= 4 for rows in leading_rows):
            # Allow up to four pixels of variation next to the marker; the
            # earlier prefix must still pass the standard flatness check.
            prefix_end -= rule[1] - rule[0]
            leading_rows = [rows[columns < prefix_end]
                            for (columns, _), rows in zip(traces, levels, strict=True)]
        if not any(rows.size >= minimum_prefix for rows in leading_rows):
            continue
        if any(rows.size and np.ptp(rows) > 2 for rows in leading_rows):
            break
        common = np.arange(rule[1], window_stop + 1)
        for columns, _ in traces:
            common = np.intersect1d(common, columns, assume_unique=True)
        if common.size and all(
            np.unique(rows[columns >= common[0]]).size >= 8 for columns, rows in traces
        ):
            return int(common[0])
    return None


def _pdf_traces_after_left_frame(roi, traces, left, width_limit):
    """Exclude a narrow solid frame from the start check when only some leads touch it."""
    occupancy = np.mean(roi[:, :width_limit + 1] <= _DASH_DARK_GRAY, axis=0)
    clear_columns = np.flatnonzero(occupancy < _SOLID_PANEL_EDGE_MINIMUM_COVERAGE)
    if not clear_columns.size or clear_columns[0] == 0:
        return None
    frame_stop = left + int(clear_columns[0])
    cuts = tuple(int(np.searchsorted(columns, frame_stop)) for columns, _ in traces)
    if not any(cuts) or 0 not in cuts:
        return None
    if any(len(columns) - cut < 2 for (columns, _), cut in zip(traces, cuts, strict=True)):
        return None
    return tuple((columns[cut:], rows[cut:]) for (columns, rows), cut in zip(traces, cuts, strict=True))


def _trim_endpoint_rules(
    gray: np.ndarray, result: DigitizationResult, *, trim_pdf_leadin: bool = False,
) -> DigitizationResult:
    """Drop endpoint rules and, for PDF recordings, confirmed flat lead-ins."""
    left, top, right, bottom = result.roi_box
    roi = gray[top:bottom, left:right]
    width_limit = max(2, round(result.grid_spacing_x_px * 0.6))
    grid_y = result.grid_spacing_y_px
    stroke_caches: dict[int, dict[int, tuple[int, int] | None]] = {
        _DASH_DARK_GRAY: {},
        _DASH_ANTIALIAS_GRAY: {},
    }

    def stroke_at(x: int, threshold: int = _DASH_ANTIALIAS_GRAY) -> tuple[int, int] | None:
        stroke_cache = stroke_caches[threshold]
        if x in stroke_cache:
            return stroke_cache[x]
        if not (0 <= x < roi.shape[1] and _is_dashed_rule(roi[:, x] <= threshold, grid_y)):
            stroke_cache[x] = None
            return None
        start, stop = x, x + 1
        while start > 0 and stop - start <= width_limit and _is_dashed_rule(
            roi[:, start - 1] <= threshold, grid_y,
        ):
            start -= 1
        while stop < roi.shape[1] and stop - start <= width_limit and _is_dashed_rule(
            roi[:, stop] <= threshold, grid_y,
        ):
            stop += 1
        stroke = None
        if stop - start <= width_limit and any(
            _is_dashed_rule(roi[:, column] <= _DASH_DARK_GRAY, grid_y)
            for column in range(start, stop)
        ):
            stroke = (left + start, left + stop)
        for column in range(start, stop):
            stroke_cache[column] = stroke
        return stroke

    bounds = []
    for lead in result.leads:
        columns = lead.trace.columns_px
        start_rule = stroke_at(int(columns[0]) - left)
        stop_rule = stroke_at(int(columns[-1]) - left)
        start = int(np.searchsorted(columns, start_rule[1])) if start_rule is not None else 0
        stop = int(np.searchsorted(columns, stop_rule[0])) if stop_rule is not None else columns.size
        bounds.append((start, stop) if stop - start >= 2 else (0, columns.size))

    if trim_pdf_leadin:
        traces = tuple((lead.trace.columns_px[start:stop], lead.trace.rows_px[start:stop])
                       for lead, (start, stop) in zip(result.leads, bounds, strict=True))
        shared_start = _pdf_leadin_start(roi, result, traces, stroke_at)
        if shared_start is None:
            after_frame = _pdf_traces_after_left_frame(roi, traces, left, width_limit)
            if after_frame is not None:
                shared_start = _pdf_leadin_start(roi, result, after_frame, stroke_at)
        if shared_start is None and all(start > 0 for start, _ in bounds) and len({x[0] for x, _ in traces}) == 1:
            # A previously identified common dashed edge and flat lead-in
            # support retrying the second marker with only dark ink.
            shared_start = _pdf_leadin_start(
                roi, result, traces, lambda x: stroke_at(x, _DASH_DARK_GRAY), allow_marker_edge=True,
            )
        if shared_start is not None:
            bounds = [(int(np.searchsorted(lead.trace.columns_px, shared_start)), stop)
                      for lead, (_, stop) in zip(result.leads, bounds, strict=True)]

    leads = []
    for lead, (start, stop) in zip(result.leads, bounds, strict=True):
        columns, rows = lead.trace.columns_px, lead.trace.rows_px
        if start == 0 and stop == columns.size:
            leads.append(lead)
            continue
        columns, rows = columns[start:stop], rows[start:stop]
        raw_time = (columns - columns[0]) / result.effective_pixel_rate_hz
        time = _uniform_time_axis(float(raw_time[-1]))
        # Preserve the original baseline offset while slicing the measured trace.
        amplitude = (np.median(lead.trace.rows_px) - rows) / grid_y
        signal = PchipInterpolator(raw_time, amplitude)(time)
        leads.append(replace(lead, time_s=time, amplitude_grid=signal,
                             trace=TraceCoordinates(columns, rows)))

    if all(before is after for before, after in zip(result.leads, leads, strict=True)):
        return result
    box = (min(int(lead.trace.columns_px[0]) for lead in leads),
           int(np.floor(min(float(np.min(lead.trace.rows_px)) for lead in leads))),
           max(int(lead.trace.columns_px[-1]) for lead in leads) + 1,
           int(np.ceil(max(float(np.max(lead.trace.rows_px)) for lead in leads))) + 1)
    return replace(result, leads=tuple(leads), waveform_box_px=box)


def _resolve_lead_names(
    lead_count: int,
    lead_names: Sequence[str] | None,
) -> tuple[str, ...]:
    """Validate supplied OCR labels or create stable generic lead names."""

    if lead_names is None:
        return tuple(f"Lead{index:02d}" for index in range(1, lead_count + 1))
    if isinstance(lead_names, str):
        raise TypeError("lead_names must be a sequence of labels, not one string.")
    names = tuple(str(name).strip() for name in lead_names)
    if len(names) != lead_count:
        raise LeadCountMismatchError(
            f"Detected {lead_count} leads, but received {len(names)} lead names."
        )
    return names


def _validate_recording(result: DigitizationResult) -> None:
    """Require two or four genuine waveform bands rather than flat lines or markers."""
    if len(result.leads) not in {2, 4}:
        raise WaveformExtractionError(
            f"detected {len(result.leads)} bands; supported EGM pages "
            "must contain 2 or 4 sustained waveform leads."
        )
    if not all(len(np.unique(lead.trace.rows_px)) >= 8 for lead in result.leads):
        raise WaveformExtractionError("no sustained waveform variation was detected.")


def _digitize_lead(
    run: tuple[np.ndarray, int],
    lead_index: int,
    lead_name: str,
    layout: ContentLayout,
    roi_left: int,
    roi_top: int,
    segment_top: int,
    source_name: str,
    column_bounds: tuple[int, int] | None = None,
) -> LeadSignal:
    """Extract one median centerline and interpolate its grid amplitude to 500 Hz."""

    # Step 1. Restrict the trace to the measured signal limits.
    trace_segment, column_offset = run
    if column_bounds is not None:
        start, stop = column_bounds
        trace_segment = trace_segment[:, start - column_offset : stop - column_offset]
        column_offset = start

    # Step 2. Take the median ink row in each occupied column.
    columns, rows = _column_medians(trace_segment)
    columns += column_offset
    if columns.size < 2:
        raise WaveformExtractionError(
            f"{source_name}: lead {lead_index} contains fewer than two trace columns."
        )

    # Step 3. Smooth isolated row changes when the layout calls for a three-point filter.
    if layout.median_window == 3:
        rows = _moving_median_three(rows)

    # Step 4. Convert upward displacement to grid divisions and subtract the median amplitude.
    amplitude_grid = (np.max(rows) - rows) / layout.grid_spacing_y_px
    amplitude_grid -= np.median(amplitude_grid)

    # Step 5. Measure elapsed time from the first sampled column using the horizontal grid.
    pixel_rate_hz = layout.grid_spacing_x_px / SECONDS_PER_SMALL_GRID
    raw_time_s = (columns - columns[0]).astype(np.float64) / pixel_rate_hz
    time_s = _uniform_time_axis(float(raw_time_s[-1]))

    # Step 6. Interpolate onto a uniform time axis and reject nonfinite or constant signals.
    signal = PchipInterpolator(raw_time_s, amplitude_grid, extrapolate=True)(time_s)
    if not np.all(np.isfinite(signal)):
        raise WaveformExtractionError(
            f"{source_name}: lead {lead_index} produced non-finite samples."
        )
    if float(np.ptp(signal)) <= np.finfo(np.float64).eps:
        raise WaveformExtractionError(
            f"{source_name}: lead {lead_index} produced a constant trace."
        )
    return LeadSignal(
        index=lead_index,
        name=lead_name,
        time_s=time_s,
        amplitude_grid=np.asarray(signal, dtype=np.float64),
        fs_hz=OUTPUT_FS_HZ,
        trace=TraceCoordinates(
            columns_px=(columns + roi_left).astype(np.int64, copy=False),
            rows_px=rows + roi_top + segment_top,
        ),
    )


def _connected_endpoint_samples(
    ink: np.ndarray,
    horizontal_gap: int,
    vertical_gap: int,
    anchor: tuple[int, float],
) -> tuple[np.ndarray, np.ndarray] | None:
    """Measure a single unambiguous ink path across a proposed extension."""
    columns = np.flatnonzero(np.any(ink, axis=0))
    if not columns.size or columns[0] != 0 or columns[-1] != ink.shape[1] - 1:
        return None
    if np.any(np.diff(columns) > horizontal_gap):
        return None

    anchor_column, anchor_row = anchor
    if np.min(np.abs(np.flatnonzero(ink[:, anchor_column]) - anchor_row)) > vertical_gap:
        return None
    labels, _ = ndimage.label(ink, structure=np.ones((3, 3), dtype=bool))
    previous_id = 0
    previous_rows = None
    for column in columns:
        rows = np.flatnonzero(ink[:, column])
        component_ids = labels[rows, column]
        component_id = component_ids[0]
        if np.any(component_ids != component_id):
            return None
        if previous_rows is not None and component_id != previous_id:
            distance = np.min(np.abs(previous_rows[:, None] - rows))
            if distance > vertical_gap:
                return None
        previous_rows, previous_id = rows, component_id
    return _column_medians(ink)


def _extend_png_lead(
    lead: LeadSignal,
    roi: np.ndarray,
    layout: ContentLayout,
    segment: tuple[int, int],
    peer_start: int,
    peer_end: int,
    pixel_rate: float,
) -> LeadSignal:
    """Restore measured points at an endpoint while retaining the existing centerline."""
    left, top, _, _ = layout.roi_box
    start_row, stop_row = segment
    columns, rows = lead.trace.columns_px, lead.trace.rows_px
    first, last = int(columns[0]), int(columns[-1])

    # Step 1. Compare both ends of the trace with the corresponding ends of the other leads.
    minimum_shortfall = _PNG_ENDPOINT_SHORTFALL_GRIDS * layout.grid_spacing_x_px
    intervals = []
    if first - peer_start >= minimum_shortfall:
        intervals.append((peer_start, first, True))
    if peer_end - last >= minimum_shortfall:
        intervals.append((last, peer_end, False))
    if not intervals:
        return lead

    # Step 2. Scale the allowed gaps between trace fragments to the measured grid.
    horizontal_gap = max(3, round(_TRACE_GAP_LIMIT_GRIDS * layout.grid_spacing_x_px))
    vertical_gap = max(1, round(_TRACE_GAP_LIMIT_GRIDS * layout.grid_spacing_y_px))
    darkest = np.min(roi)
    absolute_top = top + start_row
    extra_columns = []
    extra_rows = []

    # Step 3. Keep only dark pixels that connect back to the measured endpoint.
    for start, stop, before in intervals:
        ink = roi[start_row:stop_row, start - left:stop - left + 1] == darkest
        anchor = (stop - start, rows[0] - absolute_top) if before else (0, rows[-1] - absolute_top)
        samples = _connected_endpoint_samples(ink, horizontal_gap, vertical_gap, anchor)
        if samples is not None:
            new_columns, new_rows = samples
            extra = slice(None, -1) if before else slice(1, None)
            extra_columns.append(new_columns[extra] + start)
            extra_rows.append(new_rows[extra] + absolute_top)
    if not extra_columns:
        return lead

    # Step 4. Resample the extended trace using the original baseline.
    extended_columns = np.concatenate((columns, *extra_columns))
    extended_rows = np.concatenate((rows, *extra_rows))
    order = np.argsort(extended_columns)
    extended_columns, extended_rows = extended_columns[order], extended_rows[order]
    raw_time = (extended_columns - extended_columns[0]) / pixel_rate
    time = _uniform_time_axis(float(raw_time[-1]))
    amplitude_grid = (np.median(rows) - extended_rows) / layout.grid_spacing_y_px
    return replace(
        lead,
        time_s=time,
        amplitude_grid=PchipInterpolator(raw_time, amplitude_grid)(time),
        trace=TraceCoordinates(extended_columns, extended_rows),
    )


def _restore_png_trace_ends(
    gray: np.ndarray, result: DigitizationResult, layout: ContentLayout,
) -> DigitizationResult:
    """Use peer endpoints to revisit only clipped runs in quantized PNGs."""
    if layout.binarization != "minimum":
        return result
    left, top, right, bottom = layout.roi_box
    roi = gray[top:bottom, left:right]
    leads = []
    for lead, segment in zip(result.leads, layout.lead_segments, strict=True):
        peers = [other.trace.columns_px for other in result.leads if other.index != lead.index]
        peer_start = round(float(np.median([columns[0] for columns in peers])))
        peer_end = round(float(np.median([columns[-1] for columns in peers])))
        leads.append(_extend_png_lead(
            lead, roi, layout, segment, peer_start, peer_end, result.effective_pixel_rate_hz,
        ))
    if all(before is after for before, after in zip(result.leads, leads, strict=True)):
        return result
    box = (min(int(lead.trace.columns_px[0]) for lead in leads),
           int(np.floor(min(float(np.min(lead.trace.rows_px)) for lead in leads))),
           max(int(lead.trace.columns_px[-1]) for lead in leads) + 1,
           int(np.ceil(max(float(np.max(lead.trace.rows_px)) for lead in leads))) + 1)
    return replace(result, leads=tuple(leads), waveform_box_px=box)


def digitize_png_recording(
    image: Image.Image, source_name: str, lead_count_hint: int | None = None,
) -> DigitizationResult:
    """Digitize an uploaded PNG and recover uniquely connected endpoint ink."""
    return digitize_recording(PageGeometry(image), source_name, lead_count_hint, is_pdf=False)


def digitize_recording(
    page: PageGeometry, source_name: str, lead_count_hint: int | None, *, is_pdf: bool,
) -> DigitizationResult:
    """Validate the default panel before cleaning its trace endpoints."""
    layout = page.locate(lead_count_hint)
    result = _digitize_layout(page.gray, source_name, None, is_pdf, layout)
    _validate_recording(result)
    result = _trim_endpoint_rules(page.gray, result, trim_pdf_leadin=is_pdf)
    return result if is_pdf else _restore_png_trace_ends(page.gray, result, layout)


def digitize_image(
    image: Image.Image,
    source_name: str,
    lead_names: Sequence[str] | None = None,
    lead_count_hint: int | None = None,
    require_bordered_panel: bool = False,
    *,
    trim_endpoints: bool = True,
) -> DigitizationResult:
    """Detect content geometry and digitize every sustained waveform lead."""

    if not isinstance(image, Image.Image):
        raise TypeError("image must be a PIL.Image.Image instance.")
    if lead_count_hint not in {None, 2, 4}:
        raise ValueError("lead_count_hint must be 2, 4, or None.")
    page = PageGeometry(image)
    layout = page.locate(lead_count_hint)
    result = _digitize_layout(page.gray, source_name, lead_names, require_bordered_panel, layout)
    return _trim_endpoint_rules(page.gray, result) if trim_endpoints else result


def _digitize_layout(
    gray: np.ndarray,
    source_name: str,
    lead_names: Sequence[str] | None,
    require_bordered_panel: bool,
    layout: ContentLayout,
) -> DigitizationResult:
    """Extract signals using the selected layout, retaining original image coordinates."""
    height, width = gray.shape

    # Step 1. Check the panel boundary before accepting a report waveform.
    if require_bordered_panel and layout.panel_box == (0, 0, width, height):
        raise WaveformExtractionError(
            "No bordered EGM signal panel was detected on this report page."
        )
    names = _resolve_lead_names(layout.lead_count, lead_names)
    left, top, right, bottom = layout.roi_box
    gray_roi = gray[top:bottom, left:right]

    # Step 2. Separate trace pixels from the background and follow the main run in each lead.
    binary = _binarize(gray_roi, layout)
    runs = tuple(
        _primary_trace_run(binary[start:stop], layout.grid_spacing_x_px)
        for start, stop in layout.lead_segments
    )

    # Step 3. Find shared edge markers for bordered panels.
    trace_bounds = (
        _bordered_panel_trace_bounds(runs, layout.grid_spacing_x_px)
        if require_bordered_panel
        else tuple(None for _segment in layout.lead_segments)
    )

    # Step 4. Reconstruct each lead and retain its coordinates in the source image.
    leads = tuple(
        _digitize_lead(
            run=runs[index - 1],
            lead_index=index,
            lead_name=names[index - 1],
            layout=layout,
            roi_left=left,
            roi_top=top,
            segment_top=start,
            source_name=source_name,
            column_bounds=trace_bounds[index - 1],
        )
        for index, (start, _) in enumerate(layout.lead_segments, start=1)
    )

    # Step 5. Enclose the measured traces and return their grid and timing information.
    waveform_left = min(int(lead.trace.columns_px[0]) for lead in leads)
    waveform_right = max(int(lead.trace.columns_px[-1]) for lead in leads) + 1
    waveform_top = int(np.floor(min(float(np.min(lead.trace.rows_px)) for lead in leads)))
    waveform_bottom = int(np.ceil(max(float(np.max(lead.trace.rows_px)) for lead in leads))) + 1
    return DigitizationResult(
        source_name=source_name,
        layout_id=f"content-{layout.lead_count}lead",
        image_width=width,
        image_height=height,
        roi_box=layout.roi_box,
        leads=leads,
        output_fs_hz=OUTPUT_FS_HZ,
        effective_pixel_rate_hz=layout.grid_spacing_x_px / SECONDS_PER_SMALL_GRID,
        amplitude_unit=AMPLITUDE_UNIT,
        calibration_mode="content",
        grid_spacing_x_px=layout.grid_spacing_x_px,
        grid_detection_confidence=layout.grid_confidence_x,
        grid_spacing_y_px=layout.grid_spacing_y_px,
        vertical_grid_detection_confidence=layout.grid_confidence_y,
        amplitude_calibrated=False,
        lead_mv_per_grid=tuple(None for _lead in leads),
        lead_band_centers_px=layout.lead_centers_px,
        waveform_box_px=(waveform_left, waveform_top, waveform_right, waveform_bottom),
    )

"""Extract stacked waveform panels from supported PDF reports."""

from __future__ import annotations

from dataclasses import dataclass, replace
from itertools import combinations
import re

import numpy as np
from PIL import Image
from scipy import ndimage
from scipy.interpolate import PchipInterpolator

from . import content_locator as locator
from .digitizer import _digitize_layout, _is_dashed_rule, _trim_endpoint_rules, _validate_recording
from .pdf_chart_geometry import waveform_layouts
from .models import CalibrationError, DigitizationError, DigitizationResult, LeadSignal, TraceCoordinates, WaveformExtractionError
from .sources import PDF_RENDER_DPI, _pdf_backend


Box = tuple[int, int, int, int]


@dataclass(frozen=True, slots=True)
class PdfPanel:
    """Keep each successful PDF panel in the source page's coordinates."""

    number: int
    box: Box
    result: DigitizationResult
    layout: locator.ContentLayout | None = None


@dataclass(frozen=True, slots=True)
class PdfPageResults:
    """All continuous groups, in source order, plus the existing primary group."""

    groups: tuple[DigitizationResult, ...]
    primary_index: int
    panels: tuple[PdfPanel, ...]
    warning: str | None
    rejected: tuple[tuple[int, Box], ...] = ()


@dataclass(frozen=True, slots=True)
class PdfPageTemplate:
    summary: bool
    charts: tuple[Box, ...]
    current: bool = False


def pdf_page_templates(data: bytes) -> dict[int, PdfPageTemplate]:
    """Read report semantics and the displayed bounds of its native PDF image objects."""
    fitz = _pdf_backend()
    scale = PDF_RENDER_DPI / 72
    with fitz.open(stream=data, filetype="pdf") as document:
        pages = {}
        for page in document:
            text = page.get_text()
            summary = bool(re.search(r"arrhythmia\s+summary", text, re.IGNORECASE))
            episode = bool(re.search(r"\bEpisode\s*#\s*\d+", text, re.IGNORECASE))
            current = bool(re.search(r"^\s*Current EGM\s*$", text, re.IGNORECASE | re.MULTILINE))
            if not (summary or episode or current):
                continue
            charts = []
            if page.rotation == 0:
                for info in page.get_image_info():
                    bounds = fitz.Rect(info["bbox"]) & page.rect
                    if not bounds.is_empty:
                        charts.append(tuple(round(value * scale) for value in bounds))
            pages[page.number + 1] = PdfPageTemplate(summary, tuple(sorted(set(charts), key=lambda box: (box[1], box[0]))), current)
        return pages


def _digitize_embedded_charts(
    page: locator.PageGeometry, source_name: str, hint: int | None, template: PdfPageTemplate,
) -> PdfPageResults:
    """Recover short strips whose connected waveform lanes can be measured directly."""
    gray = page.gray
    panels = []
    for chart in template.charts:
        for layout in waveform_layouts(gray, chart, require_frame=not template.summary):
            if hint is not None and hint != layout.lead_count:
                continue
            try:
                result = _digitize_layout(gray, source_name, None, True, layout)
                _validate_recording(result)
            except DigitizationError:
                continue
            clean = _trim_endpoint_rules(gray, result, trim_pdf_leadin=not template.summary)
            panels.append(PdfPanel(len(panels) + 1, layout.roi_box, clean, layout))
    if not panels:
        raise WaveformExtractionError("No supported embedded waveform chart was detected.")
    warning = ("Summary waveform previews are separate excerpts. Verify the sweep speed and amplitude scale."
               if template.summary else None)
    panels.sort(key=lambda panel: (panel.box[1], panel.result.waveform_box_px[0]))
    return PdfPageResults(tuple(panel.result for panel in panels), 0, tuple(panels), warning)


def digitize_report_page(
    image: Image.Image | locator.PageGeometry, source_name: str, hint: int | None, template: PdfPageTemplate,
) -> PdfPageResults:
    """Keep ordinary report digitization, with a bounded fallback for embedded charts."""
    page = image if isinstance(image, locator.PageGeometry) else locator.PageGeometry(image)

    # Step 1. Read the embedded charts directly on summary pages.
    if template.summary:
        return _digitize_embedded_charts(page, source_name, hint, template)

    # Step 2. Try the stacked panels first and fall back to embedded charts if extraction fails.
    try:
        standard = digitize_stacked_page(page, source_name, hint,
                                         recover_clipped_lead=bool(template.charts and not template.current))
    except DigitizationError as original:
        try:
            return _digitize_embedded_charts(page, source_name, hint, template)
        except DigitizationError:
            raise original from None

    # Step 3. Look for short traces in rejected panels without replacing the successful ones.
    if standard.rejected and template.charts:
        return _recover_rejected_panels(page, source_name, template, standard, hint)
    return standard


def _short_terminal_run(signal, runs, grid_x, grid_y):
    """Find a short trace near the left frame that ends at a dashed marker."""
    margin = round(grid_x / 2)
    for start, stop in runs:
        if start > grid_x:
            break
        if stop - start < 2.5 * grid_x:
            continue
        if any(_is_dashed_rule(signal[:, column], grid_y)
               for column in range(max(0, stop - margin), min(signal.shape[1], stop + margin))):
            return start, stop
    return None


def _recover_rejected_panels(page, source_name, template, standard, hint):
    """Retain separately timed excerpts when a valid report panel contains pauses or short traces."""
    gray = page.gray
    grid = page.grid
    recovered, remaining = [], []
    last_number = max(standard.panels[-1].number, standard.rejected[-1][0])
    for number, panel in standard.rejected:
        left, top, right, bottom = panel
        dx, _, dy, _ = grid
        has_chart = any(x0 - dx <= left and right <= x1 + dx and y0 - dy <= top < y1
                        for x0, y0, x1, y1 in template.charts)
        sibling = min(standard.panels, key=lambda part: abs(part.number - number))
        lead_count = hint or len(sibling.result.leads)
        if not has_chart or (not template.current and lead_count != 2):
            remaining.append((number, panel))
            continue

        short_tail = False
        if template.current:
            windows = [panel]
        else:
            margin = max(2, round(dx / 2))
            upper_center, lower_center = sibling.result.lead_band_centers_px
            projected_lower = top + lower_center - sibling.box[1]
            band_bottom = min(bottom - round(dy), projected_lower + round(.6 * (lower_center - upper_center)))
            signal = gray[top + round(dy):band_bottom, left + margin:right - margin] <= locator._DARK_PIXEL_THRESHOLD
            active = ndimage.binary_closing(np.count_nonzero(signal, axis=0) >= 2,
                                            structure=np.ones(max(3, round(dx * .55))))
            edges = np.flatnonzero(np.diff(active, prepend=False, append=False))
            runs = tuple(zip(edges[::2], edges[1::2], strict=True))
            sustained = [(start, stop) for start, stop in runs if stop - start >= 5 * dx]
            if not sustained and number == last_number and sibling.number == number - 1:
                terminal_run = _short_terminal_run(signal, runs, dx, dy)
                if terminal_run is not None:
                    sustained = [terminal_run]
                    short_tail = True
            windows = [(left + int(x1), top, min(right, left + margin + int(x2) + round(dx)), band_bottom)
                       for x1, x2 in sustained]
        for window in windows:
            candidates = [window]
            if not template.current:
                x0, y0, x1, y1 = window
                ink = gray[y0:y1, x0:x1] <= locator._DARK_PIXEL_THRESHOLD
                dark_columns = np.flatnonzero(np.mean(ink, axis=0) >= .12)
                starts = [int(column) for column in dark_columns if _is_dashed_rule(ink[:, column], dy)]
                candidates.extend((max(x0, x0 + column - round(4 * dx)), y0, x1, y1)
                                  for index, column in enumerate(starts)
                                  if 2 * dx < column < x1 - x0 - 3 * dx
                                  and (not index or column - starts[index - 1] > 1))
            for candidate in candidates:
                try:
                    observed = locator._lead_centers(gray, candidate, dx, (), quantized=page.quantized)
                    if len(observed) < lead_count:
                        continue
                    centers = observed
                    if len(observed) != lead_count:
                        projected = tuple(top + y - sibling.box[1] for y in sibling.result.lead_band_centers_px)
                        if len(projected) != lead_count:
                            continue
                        centers = min(combinations(observed, lead_count), key=lambda proposal: sum(
                            (a - b) ** 2 for a, b in zip(proposal, projected, strict=True)
                        ))
                        if any(abs(a - b) > 3 * dy for a, b in zip(centers, projected, strict=True)):
                            continue
                    layout = locator._locate_within_panel(page, candidate, lead_count,
                                                           measured_centers=centers)
                    result, layout = _digitize_panel(gray, source_name, layout,
                                                     recover_clipped_lead=not template.current)
                    _validate_recording(result)
                except DigitizationError:
                    continue
                cleaned = _trim_endpoint_rules(gray, result, trim_pdf_leadin=True)
                part = PdfPanel(number, candidate, cleaned, layout)
                if short_tail:
                    seam = [sibling, replace(part, box=panel)]
                    _recheck_seam_grid(gray, seam, use_frame_width=True)
                    if not (_can_join(*seam) and _synchronized(seam)):
                        continue
                recovered.append(part)
                break
        if not any(part.number == number for part in recovered):
            remaining.append((number, panel))
    if not recovered:
        return standard

    panels = tuple(sorted((*standard.panels, *recovered), key=lambda item: (item.number, item.box[0])))
    frames = {panel.number: panel.box for panel in standard.panels}
    frames.update(standard.rejected)
    merged = _merge_recovered_groups(gray, standard.groups + tuple(p.result for p in recovered), panels, frames)
    primary = standard.groups[standard.primary_index]
    primary_roi = (primary.panel_rois or (primary.roi_box,))[0]
    primary_index = next(i for i, (members, _) in enumerate(merged)
                         if any(panel.result.roi_box == primary_roi for panel in members))
    groups = tuple(result if result is not None else _stitch(members) for members, result in merged)
    notes = []
    if len(groups) > 1:
        notes.append("The page contains waveform excerpts retained as separate parts.")
    if remaining:
        notes.append(f"Panels without extractable waveforms: {', '.join(str(n) for n, _ in remaining)}.")
    return PdfPageResults(groups, primary_index, panels, " ".join(notes) or None, tuple(remaining))


def _merge_recovered_groups(gray, groups, panels, frames):
    """Check recovered excerpts against adjacent rows using the original panel borders."""
    positions = {panel.result.roi_box: index for index, panel in enumerate(panels)}
    by_roi = {panel.result.roi_box: replace(panel, box=frames[panel.number]) for panel in panels}
    ordered = sorted(groups, key=lambda group: positions[(group.panel_rois or (group.roi_box,))[0]])
    merged = []
    for result in ordered:
        members = [by_roi[roi] for roi in result.panel_rois or (result.roi_box,)]
        if merged:
            previous, _ = merged[-1]
            seam = [previous[-1], members[0]]
            _recheck_seam_grid(gray, seam, use_frame_width=True)
            if _can_join(*seam) and _synchronized(seam):
                previous[-1], members[0] = seam
                merged[-1] = (previous + members, None)
                continue
        merged.append((members, result))
    return merged


def _stack_boxes(image_width, grid_x, lines, lowest: Box) -> tuple[Box, ...]:
    """Use the pairs of close borders that separate a stack of aligned panels."""
    left, top, right, _ = lowest
    if top == 0:
        return (lowest,)
    tolerance = image_width * locator._PANEL_ENDPOINT_TOLERANCE
    aligned = [(y, x1, x2) for y, x1, x2 in lines if y <= top
               and abs(x1 - left) <= tolerance and abs(x2 - right) <= tolerance]
    if not aligned:
        return (lowest,)
    start = aligned[0][0]
    boxes = []
    maximum_gap = max(6, round(locator._PANEL_SEPARATOR_GRIDS * grid_x))
    minimum_height = locator._PANEL_MINIMUM_HEIGHT_GRIDS * grid_x
    for previous, current in zip(aligned, aligned[1:]):
        end, next_top = previous[0], current[0]
        if next_top - end <= maximum_gap:
            if end - start > minimum_height:
                boxes.append((left, start, right, end))
            start = next_top
    return (*boxes, lowest)


def _seam_edges_match(previous: PdfPanel, following: PdfPanel) -> bool:
    """Check that corresponding leads reach the seam at compatible positions."""
    first, second = previous.result, following.result
    if following.number != previous.number + 1 or len(first.leads) != len(second.leads):
        return False
    if not np.isclose(first.grid_spacing_x_px, second.grid_spacing_x_px, rtol=.02):
        return False
    seam_tolerance = 1.5 * first.grid_spacing_x_px
    for lead, next_lead, center, next_center in zip(
        first.leads, second.leads, first.lead_band_centers_px, second.lead_band_centers_px, strict=True
    ):
        if (previous.box[2] - 1 - lead.trace.columns_px[-1] > seam_tolerance
                or next_lead.trace.columns_px[0] - following.box[0] > seam_tolerance
                or abs((center - previous.box[1]) - (next_center - following.box[1]))
                > 3 * first.grid_spacing_y_px):
            return False
    return True


def _can_join(previous: PdfPanel, following: PdfPanel) -> bool:
    return (_seam_edges_match(previous, following)
            and np.isclose(previous.result.grid_spacing_y_px, following.result.grid_spacing_y_px, rtol=.03))


def _recheck_seam_grid(gray: np.ndarray, panels: list[PdfPanel], *, use_frame_width: bool = False) -> None:
    """Resolve a vertical-grid disagreement with more of each printed panel."""
    for index, (previous, following) in enumerate(zip(panels, panels[1:])):
        if (_can_join(previous, following) or not _seam_edges_match(previous, following)
                or not _synchronized([previous, following])):
            continue
        measurements = []
        for panel in (previous, following):
            left, _, right, _ = panel.result.roi_box
            frame_left, top, frame_right, bottom = panel.box
            margin = round(panel.result.grid_spacing_x_px)
            if use_frame_width:
                left, right = frame_left + margin, frame_right - margin
            signal_bottom = min(bottom, panel.result.roi_box[3] + 3 * margin)
            sample = gray[top + margin:signal_bottom, left:right]
            try:
                measurements.append(locator.estimate_grid_spacing(
                    sample, axis=0, nominal_spacing_px=panel.result.grid_spacing_x_px,
                ))
            except CalibrationError:
                break
        if len(measurements) != 2 or not np.isclose(measurements[0][0], measurements[1][0], rtol=.03):
            continue
        if not any(np.isclose(panel.result.grid_spacing_y_px, spacing, rtol=.03)
                   for panel, (spacing, _) in zip((previous, following), measurements, strict=True)):
            continue
        for offset, (panel, (spacing, confidence)) in enumerate(zip((previous, following), measurements, strict=True)):
            result = panel.result
            if np.isclose(result.grid_spacing_y_px, spacing, rtol=.03):
                continue
            leads = tuple(replace(lead, amplitude_grid=lead.amplitude_grid * (result.grid_spacing_y_px / spacing))
                          for lead in result.leads)
            panels[index + offset] = replace(
                panel, result=replace(result, leads=leads, grid_spacing_y_px=spacing,
                                      vertical_grid_detection_confidence=confidence),
                layout=replace(panel.layout, grid_spacing_y_px=spacing, grid_confidence_y=confidence),
            )


def _synchronized(panels: list[PdfPanel]) -> bool:
    """Check that the lead spans agree within a small grid inside every panel."""
    for panel in panels:
        result = panel.result
        starts = [lead.trace.columns_px[0] for lead in result.leads]
        ends = [lead.trace.columns_px[-1] for lead in result.leads]
        if max(starts) - min(starts) > result.grid_spacing_x_px or max(ends) - min(ends) > result.grid_spacing_x_px:
            return False
    return True


def _enclose(boxes: tuple[Box, ...]) -> Box:
    left, top, right, bottom = zip(*boxes, strict=True)
    return min(left), min(top), max(right), max(bottom)


def _aligned_samples(lead: LeadSignal, columns: np.ndarray, grid_y: float) -> np.ndarray:
    """Sample the shared panel interval without changing the lead's baseline."""
    trace = lead.trace
    if columns[0] == trace.columns_px[0] and columns.size <= lead.amplitude_grid.size:
        return lead.amplitude_grid[:columns.size]

    # A later start can fall between 500 Hz samples. Interpolate the original
    # trace and anchor its displacement to the first already centered sample.
    # This also retains the pre-trim median when an endpoint was removed.
    rows = PchipInterpolator(trace.columns_px, trace.rows_px, extrapolate=False)(columns)
    return lead.amplitude_grid[0] + (trace.rows_px[0] - rows) / grid_y


def _stitch(panels: list[PdfPanel]) -> DigitizationResult:
    """Concatenate aligned, independently centered panel signals and their trace paths."""
    results = [panel.result for panel in panels]
    first = results[0]

    # Step 1. Use only the time span shared by all leads within each panel.
    sample_columns = []
    for result in results:
        start = max(lead.trace.columns_px[0] for lead in result.leads)
        stop = min(lead.trace.columns_px[-1] for lead in result.leads)
        pixels_per_sample = result.effective_pixel_rate_hz / result.output_fs_hz
        count = int(np.floor((stop - start) / pixels_per_sample + 1e-12)) + 1
        sample_columns.append(np.minimum(start + np.arange(count) * pixels_per_sample, stop))

    # Step 2. Place the aligned samples on one continuous time axis.
    time_s = np.arange(sum(len(columns) for columns in sample_columns), dtype=np.float64) / first.output_fs_hz
    leads = []

    # Step 3. Join matching leads in panel order and keep the offsets of the original traces.
    for index, lead in enumerate(first.leads):
        amplitudes, traces = [], []
        for result, columns in zip(results, sample_columns, strict=True):
            panel_lead = result.leads[index]
            amplitudes.append(_aligned_samples(panel_lead, columns, result.grid_spacing_y_px))
            traces.append(panel_lead.trace)
        starts = tuple(np.cumsum([0, *(trace.columns_px.size for trace in traces[:-1])]).tolist())
        leads.append(replace(lead, time_s=time_s, amplitude_grid=np.concatenate(amplitudes),
                             trace=TraceCoordinates(np.concatenate([trace.columns_px for trace in traces]),
                                                    np.concatenate([trace.rows_px for trace in traces]), starts)))

    # Step 4. Retain the panel boundaries so the overlay can show where each segment came from.
    rois = tuple(result.roi_box for result in results)
    return replace(first, leads=tuple(leads), panel_rois=rois, roi_box=_enclose(rois),
                   waveform_box_px=_enclose(tuple(result.waveform_box_px for result in results)))


def _digitize_panel(gray, source_name, layout, *, recover_clipped_lead):
    result = _digitize_layout(gray, source_name, None, True, layout)
    if not recover_clipped_lead or len(result.leads) != 2:
        return result, layout

    upper, lower = (lead.trace for lead in result.leads)
    spacing = layout.grid_spacing_x_px
    if (upper.columns_px[-1] - upper.columns_px[0]
            <= lower.columns_px[-1] - lower.columns_px[0] + 2 * spacing):
        return result, layout

    left, top, right, bottom = layout.roi_box
    _, center = layout.lead_centers_px
    lower_top = top + layout.lead_segments[1][0]
    search_bottom = min(layout.panel_box[3], bottom + round(4 * spacing))
    if search_bottom <= bottom:
        return result, layout
    _, component_bottom = locator._component_envelope(gray, center, lower_top, search_bottom,
                                                       left, right, spacing)
    if not bottom < component_bottom < search_bottom:
        return result, layout
    expanded_bottom = min(search_bottom, component_bottom + round(spacing / 2))
    expanded_layout = replace(layout, roi_box=(left, top, right, expanded_bottom),
                              lead_segments=(layout.lead_segments[0],
                                             (lower_top - top, expanded_bottom - top)))
    try:
        expanded = _digitize_layout(gray, source_name, None, True, expanded_layout)
    except DigitizationError:
        return result, layout
    expanded_lower = expanded.leads[1].trace
    if (expanded_lower.columns_px[0] <= lower.columns_px[0]
            and expanded_lower.columns_px[-1] >= lower.columns_px[-1]
            and abs(expanded_lower.columns_px[0] - upper.columns_px[0]) <= 2 * spacing
            and abs(expanded_lower.columns_px[-1] - upper.columns_px[-1]) <= 2 * spacing):
        return replace(expanded, leads=(result.leads[0], expanded.leads[1]),
                       waveform_box_px=_enclose((result.waveform_box_px, expanded.waveform_box_px))), expanded_layout
    return result, layout


def digitize_stacked_page(
    image: Image.Image | locator.PageGeometry, source_name: str, lead_count_hint: int | None,
    *, recover_clipped_lead: bool = False,
) -> PdfPageResults:
    """Digitize each panel and keep all groups that cannot be joined safely."""
    page = image if isinstance(image, locator.PageGeometry) else locator.PageGeometry(image)
    gray = page.gray

    # Step 1. Use aligned horizontal borders to find the panels from top to bottom.
    boxes = _stack_boxes(page.image.width, page.grid[0], page.lines, page.panel)
    panels: list[PdfPanel] = []
    errors: dict[int, DigitizationError] = {}

    # Step 2. Extract and validate the leads in each panel independently.
    for number, box in enumerate(boxes, 1):
        try:
            layout = locator._locate_within_panel(page, box, lead_count_hint)
            result, layout = _digitize_panel(gray, source_name, layout,
                                             recover_clipped_lead=recover_clipped_lead and len(boxes) > 1)
            _validate_recording(result)
        except DigitizationError as exc:
            errors[number] = exc
        else:
            panels.append(PdfPanel(number, box, result, layout))
    if not panels:
        raise errors[len(boxes)]
    if len(boxes) == 1:
        return PdfPageResults((_trim_endpoint_rules(gray, panels[0].result, trim_pdf_leadin=True),), 0, (), None)

    # Step 3. Trim endpoint markers only when the leads still share a time interval.
    cleaned = []
    for panel in panels:
        result = _trim_endpoint_rules(gray, panel.result, trim_pdf_leadin=True)
        if max(lead.trace.columns_px[0] for lead in result.leads) >= min(
            lead.trace.columns_px[-1] for lead in result.leads
        ):
            result = panel.result
        cleaned.append(replace(panel, result=result))

    # Step 4. Check the grid at each seam and group only compatible neighboring panels.
    _recheck_seam_grid(gray, cleaned)
    groups: list[list[PdfPanel]] = []
    for index, panel in enumerate(cleaned):
        if not index:
            groups.append([panel])
            continue
        join = _can_join(cleaned[index - 1], panel) and _synchronized(cleaned[index - 1:index + 1])
        if not join:
            # A small endpoint trim may move an otherwise valid seam away from its border.
            shift = panel.result.waveform_box_px[0] - panels[index].result.waveform_box_px[0]
            join = (shift <= 1.5 * panel.result.grid_spacing_x_px
                    and _can_join(panels[index - 1], panels[index])
                    and _synchronized(panels[index - 1:index + 1]))
        if join:
            groups[-1].append(panel)
        else:
            groups.append([panel])
    count = len(cleaned[-1].result.leads) if cleaned[-1].number == len(boxes) else None

    # Step 5. Select the primary group while retaining every other usable group.
    primary_index = max(range(len(groups)), key=lambda i: (
        count is None or len(groups[i][0].result.leads) == count, len(groups[i]), groups[i][-1].number,
    ))

    # Step 6. Join each continuous group and report any gaps or rejected panels.
    results = tuple(_stitch(group) if len(group) > 1 else group[0].result for group in groups)
    notes = []
    if errors:
        notes.append(f"Panels without extractable waveforms: {', '.join(map(str, errors))}.")
    if len(results) > 1:
        notes.append("Some panels could not be joined confidently and are available as separate parts.")
    rejected = tuple((number, boxes[number - 1]) for number in errors)
    return PdfPageResults(results, primary_index, tuple(cleaned), " ".join(notes) or None, rejected)

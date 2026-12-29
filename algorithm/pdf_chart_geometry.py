"""Locate waveform lanes in an embedded PDF image from its printed ink and grid."""

from dataclasses import dataclass
from itertools import combinations

import numpy as np
from scipy import ndimage

from . import content_locator as locator
from .digitizer import _column_medians
from .models import CalibrationError


@dataclass(frozen=True)
class Band:
    left: int
    top: int
    right: int
    bottom: int
    center: int


def _straight_runs(mask, length):
    for row, values in enumerate(mask):
        edges = np.flatnonzero(np.diff(values, prepend=False, append=False))
        for start, stop in zip(edges[::2], edges[1::2], strict=True):
            if stop - start >= length:
                yield row, start, stop


def _bands(mask, dx, dy):
    labels, _ = ndimage.label(mask, np.ones((3, 3)))
    for label, (rows, columns) in enumerate(ndimage.find_objects(labels), 1):
        if columns.stop - columns.start < 4 * dx or rows.stop - rows.start < .6 * dy:
            continue
        _, centers = _column_medians(labels[rows, columns] == label)
        if np.ptp(np.percentile(centers, (10, 90))) >= .55 * dy:
            yield Band(columns.start, rows.start, columns.stop, rows.stop, rows.start + round(np.median(centers)))


def _candidate_bands(gray, dx, dy):
    dark = gray <= locator._DARK_PIXEL_THRESHOLD
    horizontal = tuple(_straight_runs(dark, round(12 * dx)))
    vertical = tuple(_straight_runs(dark.T, round(14 * dy)))
    strong = dark.copy()
    for row, left, right in horizontal:
        strong[row, left:right] = False
    for column, top, bottom in vertical:
        strong[top:bottom, column] = False
    coarse = dark.copy()
    for row, left, right in locator._long_horizontal_lines(gray):
        coarse[row, left:right] = False
    for column, top, bottom in locator._long_horizontal_lines(gray.T):
        coarse[top:bottom, column] = False
    # A second measure preserves near-horizontal waveform intervals but removes plot corners.
    corner_gap = max(2, round(min(dx, dy) / 4))
    framed = dark.copy()
    for column, top, bottom in vertical:
        for row, left, right in horizontal:
            if min(abs(row - top), abs(row - bottom)) <= corner_gap and min(
                abs(column - left), abs(column - right),
            ) <= corner_gap:
                framed[top:bottom, column] = False
                framed[row, left:right] = False
    return set((*_bands(strong, dx, dy), *_bands(coarse, dx, dy), *_bands(framed, dx, dy)))


def _align_bands(bands, dx, dy):
    proposals = []
    ordered = sorted(bands, key=lambda band: (band.center, band.left, band.right, band.top, band.bottom))
    for upper, lower in combinations(ordered, 2):
        left, right = max(upper.left, lower.left), min(upper.right, lower.right)
        width = right - left
        smaller_width = min(upper.right - upper.left, lower.right - lower.left)
        if width < max(4 * dx, .70 * smaller_width):
            continue
        if lower.center - upper.center < 3 * dy or not -dy <= lower.top - upper.bottom <= 8 * dy:
            continue
        proposals.append((width, left, right, upper, lower))
    accepted = []
    for _, left, right, upper, lower in sorted(proposals, key=lambda row: (-row[0], row[1])):
        if any(min(right, r) > max(left, l) and min(lower.bottom, b.bottom) - max(upper.top, a.top) >= 3 * dy
               for l, r, a, b in accepted):
            continue
        accepted.append((left, right, upper, lower))
    windows = []
    for left, right, upper, lower in sorted(accepted, key=lambda row: row[0]):
        for i, (previous_left, previous_right, uppers, lowers) in enumerate(windows):
            if upper in uppers or lower in lowers:
                windows[i] = (min(left, previous_left), max(right, previous_right),
                              (*uppers, upper), (*lowers, lower))
                break
        else:
            windows.append((left, right, (upper,), (lower,)))
    return windows


def _extend_start(image, x0, y0, hinge, y1, dx):
    """Follow moving ink left from a measured waveform component."""
    gap = max(2, round(dx / 2))
    ink = image[y0:y1, :x0 + 1] <= locator._DARK_PIXEL_THRESHOLD
    traces = (ink[:hinge - y0], ink[hinge - y0:])
    shared = np.flatnonzero(np.any(traces[0], axis=0) & np.any(traces[1], axis=0))
    if not shared.size or x0 - shared[-1] > gap:
        return x0
    gaps = np.flatnonzero(np.diff(shared) > gap)
    left = int(shared[gaps[-1] + 1]) if gaps.size else int(shared[0])
    dividers = np.flatnonzero(np.mean(ink[:, :x0], axis=0) >= .85)
    if dividers.size:
        left = max(left, int(dividers[-1]) + 1)
    changes = []
    for lane in traces:
        columns, rows = _column_medians(lane[:, left:])
        changes.extend(columns[1:][np.abs(np.diff(rows)) >= 2] + left)
    motion = np.unique(changes)
    if not motion.size or x0 - motion[-1] > 2 * dx:
        return x0
    gaps = np.flatnonzero(np.diff(motion) > 2 * dx)
    first = int(motion[gaps[-1] + 1]) if gaps.size else int(motion[0])
    return max(left, first - gap)


def _has_plot_border(image, dx, dy):
    horizontal = locator._long_horizontal_lines(image)
    vertical = locator._long_horizontal_lines(image.T)
    for (top, left, right), (bottom, left_end, right_end) in combinations(horizontal, 2):
        if bottom - top < 8 * dy or max(abs(left - left_end), abs(right - right_end)) > dx:
            continue
        upright = [column for column, y0, y1 in vertical if y0 <= top + dy and y1 >= bottom - dy]
        if all(any(abs(column - edge) <= dx for column in upright) for edge in (left, right)):
            return True
    return False


def waveform_layouts(gray, chart, *, require_frame=False):
    # Step 1. Crop the embedded chart and measure its grid in both directions.
    left, top, right, bottom = chart
    image = gray[top:bottom, left:right]
    try:
        dx, confidence_x, dy, confidence_y = locator.estimate_grid_geometry(image)
    except CalibrationError:
        return

    # Step 2. Check for a closed plot border when the report layout requires one.
    if require_frame and not _has_plot_border(image, dx, dy):
        return

    # Step 3. Pair neighboring waveform bands that overlap in time.
    for x0, x1, upper, lower in _align_bands(_candidate_bands(image, dx, dy), dx, dy):
        y0 = max(0, min(band.top for band in upper) - round(dy / 2))
        hinge = (max(band.bottom for band in upper) + min(band.top for band in lower)) // 2
        y1 = min(image.shape[0], max(band.bottom for band in lower) + round(dy / 2))

        # Step 4. Recover short stretches of ink at the edges of the two traces.
        x0 = _extend_start(image, x0, y0, hinge, y1, dx)
        # An individual connected component can end before the visible lane does.
        # Extend only while both lanes have ink at the same time position.
        ink = image[y0:y1, x1:] <= locator._DARK_PIXEL_THRESHOLD
        both = np.any(ink[:hinge - y0], axis=0) & np.any(ink[hinge - y0:], axis=0)
        columns = np.flatnonzero(both)
        gap = max(2, round(dx / 2))
        if columns.size and columns[0] < gap:
            breaks = np.flatnonzero(np.diff(columns) > gap)
            end = columns[breaks[0]] if breaks.size else columns[-1]
            x1 += int(end) + 1

        # Step 5. Map the waveform bounds back to the page and split the two leads.
        roi = (left + x0, top + y0, left + x1, top + y1)
        density = float(np.mean(image[y0:y1, x0:x1] <= locator._DARK_PIXEL_THRESHOLD))
        yield locator.ContentLayout(roi, ((0, hinge - y0), (hinge - y0, y1 - y0)),
                                    (top + round(np.median([band.center for band in upper])),
                                     top + round(np.median([band.center for band in lower]))), chart,
                                    dx, confidence_x, dy, confidence_y, "percentile", None, 100 * density, None)

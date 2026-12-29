"""Automatic lead-label and vertical-amplitude calibration from EGM references."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import cache, partial
import os
import re
from typing import Any

import numpy as np

os.environ.setdefault("ORT_DISABLE_TELEMETRY", "1")

import onnxruntime as ort
from PIL import Image
from rapidocr import RapidOCR
from scipy import ndimage, signal

from .lead_vocabulary import (
    LABEL_BAND_CENTERS,
    MIN_MATCH_MARGIN,
    MIN_MATCH_SCORE,
    canonicalize_lead_label,
)
from .content_locator import PageGeometry, estimate_grid_geometry, reference_region
from .models import (
    CalibrationError,
    DigitizationResult,
    LeadCountMismatchError,
    WaveformExtractionError,
)


_MV_PATTERN = re.compile(r"(?<!\d)(0?[.,]?\d+(?:[.,]\d+)?)\s*m\s*v", re.IGNORECASE)
_TRUNCATED_MV_PATTERN = re.compile(
    r"^\s*\(\s*(0?[.,]?\d+(?:[.,]\d+)?)\s*[.:;]?\s*m\s*\)?\s*$",
    re.IGNORECASE,
)
_DUPLICATED_PAREN_MV_PATTERN = re.compile(r"^\s*11\s*m\s*[vy]\s*$", re.IGNORECASE)
_TEN_MV_DECIMAL_ARTIFACT_PATTERN = re.compile(
    r"^\s*\(\s*1\.0\s*;\s*m\s*\)?\s*$",
    re.IGNORECASE,
)
_REFERENCE_PREFLIGHT_WIDTH_PX = 700


@dataclass(frozen=True, slots=True)
class OCRLine:
    """Store one OCR string with confidence and a crop-relative rectangular box."""

    text: str
    confidence: float
    box: tuple[float, float, float, float]

    @property
    def center_y(self) -> float:
        """Return the vertical center of this OCR line."""

        return (self.box[1] + self.box[3]) / 2.0


@dataclass(frozen=True, slots=True)
class ReferenceLead:
    """Describe one ordered lead configuration and any detected mV calibration."""

    name: str
    calibration_mv: float | None
    pulse_height_px: float | None
    mv_per_grid: float | None
    label_confidence: float
    calibration_confidence: float | None


@dataclass(frozen=True, slots=True)
class ReferenceAnalysis:
    """Collect automatically recognized reference information for one image or page."""

    leads: tuple[ReferenceLead, ...]
    region_description: str
    grid_spacing_y_px: float | None
    grid_confidence: float | None
    raw_text: str

    @property
    def has_reference(self) -> bool:
        """Return whether at least one supported lead label was recognized."""

        return bool(self.leads)

    @property
    def labels_complete(self) -> bool:
        """Return whether the analysis contains one or more ordered lead labels."""

        return bool(self.leads) and all(lead.name for lead in self.leads)

    @property
    def calibration_complete(self) -> bool:
        """Return whether every recognized lead has a trustworthy mV scale."""

        return bool(self.leads) and all(lead.mv_per_grid is not None for lead in self.leads)


@dataclass(frozen=True, slots=True)
class _LeadCandidate:
    """Keep one canonical lead-label candidate before prefix deduplication."""

    prefix: str
    name: str
    confidence: float
    match_score: float
    center_y: float


@dataclass(frozen=True, slots=True)
class _DarkComponent:
    """Store one isolated dark component with its crop-relative geometry."""

    area: int
    left: int
    top: int
    right: int
    bottom: int
    mask: np.ndarray


def _ocr_lines(
    result: Any,
    *,
    scale: float = 1.0,
    x_offset: float = 0.0,
    y_offset: float = 0.0,
) -> tuple[OCRLine, ...]:
    """Convert RapidOCR output into normalized crop-relative line records."""

    if result.txts is None or result.boxes is None or result.scores is None:
        return ()
    lines = []
    for text, box, confidence in zip(result.txts, result.boxes, result.scores, strict=True):
        xs = [float(point[0]) / scale + x_offset for point in box]
        ys = [float(point[1]) / scale + y_offset for point in box]
        lines.append(
            OCRLine(
                text=str(text),
                confidence=float(confidence),
                box=(min(xs), min(ys), max(xs), max(ys)),
            )
        )
    return tuple(lines)


def _deduplicate_lines(lines: tuple[OCRLine, ...]) -> tuple[OCRLine, ...]:
    """Remove repeated full-image and band-scan OCR lines while keeping the strongest."""

    selected: dict[tuple[str, int], OCRLine] = {}
    for line in lines:
        key = re.sub(r"\W+", "", line.text.casefold()), round(line.center_y / 8.0)
        previous = selected.get(key)
        if previous is None or line.confidence > previous.confidence:
            selected[key] = line
    return tuple(selected.values())


def _parse_mv(text: str) -> float | None:
    """Parse a positive millivolt value from one OCR line."""

    normalized = text.replace("·", ".").replace("O", "0").replace("o", "0")
    if _DUPLICATED_PAREN_MV_PATTERN.fullmatch(normalized):
        normalized = "1 mV"
    if _TEN_MV_DECIMAL_ARTIFACT_PATTERN.fullmatch(normalized):
        normalized = "10 mV"
    normalized = re.sub(r"(?<=\d)\s*[:;]\s*(?=\d)", ".", normalized)
    normalized = re.sub(
        r"(?<=\d)\s*[.:;]\s*(?=m\s*[vy]\b)",
        " ",
        normalized,
        flags=re.IGNORECASE,
    )
    normalized = re.sub(r"(?<=m)\s*y\b", "V", normalized, flags=re.IGNORECASE)
    match = _MV_PATTERN.search(normalized)
    if match is None:
        match = _TRUNCATED_MV_PATTERN.fullmatch(normalized)
    if match is None:
        return None
    value = float(match.group(1).replace(",", "."))
    return value if 0.001 <= value <= 100.0 else None


def _lead_candidates(lines: tuple[OCRLine, ...]) -> tuple[_LeadCandidate, ...]:
    """Convert OCR strings into confident canonical lead-label candidates."""

    candidates = []
    for line in lines:
        name, match_score, match_margin = canonicalize_lead_label(line.text)
        if match_score < MIN_MATCH_SCORE or match_margin < MIN_MATCH_MARGIN:
            continue
        candidates.append(
            _LeadCandidate(
                prefix=name.split(":", 1)[0],
                name=name,
                confidence=line.confidence,
                match_score=match_score,
                center_y=line.center_y,
            )
        )
    return tuple(candidates)


def _has_reference_evidence(lines: tuple[OCRLine, ...]) -> bool:
    """Return whether a lightweight OCR pass found a lead label or mV value."""

    return bool(_lead_candidates(lines)) or any(
        _parse_mv(line.text) is not None for line in lines
    )


def _select_leads(
    candidates: tuple[_LeadCandidate, ...],
    expected_count: int | None,
) -> tuple[_LeadCandidate, ...]:
    """Keep one strongest candidate per lead prefix and restore top-to-bottom order."""

    best_by_prefix: dict[str, _LeadCandidate] = {}
    for candidate in candidates:
        previous = best_by_prefix.get(candidate.prefix)
        if previous is None or (candidate.match_score, candidate.confidence) > (
            previous.match_score,
            previous.confidence,
        ):
            best_by_prefix[candidate.prefix] = candidate
    selected = tuple(sorted(best_by_prefix.values(), key=lambda item: item.center_y))
    if expected_count is None or len(selected) <= expected_count:
        return selected
    strongest = sorted(
        selected,
        key=lambda item: (item.match_score, item.confidence),
        reverse=True,
    )[:expected_count]
    return tuple(sorted(strongest, key=lambda item: item.center_y))


def _estimate_reference_grid_y(gray: np.ndarray) -> tuple[float, float] | tuple[None, None]:
    """Prefer mutually supported x/y periods, with a conservative y-only fallback."""

    if gray.shape[0] < 64 or gray.shape[1] < 64:
        return None, None
    try:
        _spacing_x, _confidence_x, spacing_y, confidence_y = estimate_grid_geometry(gray)
    except CalibrationError:
        column_indices = np.linspace(
            0,
            gray.shape[1] - 1,
            min(256, gray.shape[1]),
            dtype=np.int64,
        )
        darkness = np.minimum(255.0 - gray[:, column_indices].T, 140.0)
        darkness -= np.mean(darkness, axis=1, keepdims=True)
        fft_length = 1 << (gray.shape[0] * 4 - 1).bit_length()
        power = np.mean(np.abs(np.fft.rfft(darkness, n=fft_length, axis=1)) ** 2, axis=0)
        power = ndimage.gaussian_filter1d(power, 1.0)
        frequencies = np.fft.rfftfreq(fft_length)
        candidates = np.flatnonzero(
            (frequencies >= 1.0 / 40.0) & (frequencies <= 1.0 / 4.0)
        )
        peaks, _properties = signal.find_peaks(power[candidates])
        if peaks.size == 0:
            return None, None
        peak_indices = candidates[peaks]
        peak_index = int(peak_indices[np.argmax(power[peak_indices])])
        confidence = float(
            power[peak_index]
            / max(np.median(power[candidates]), np.finfo(float).eps)
        )
        if confidence < 5.0:
            return None, None
        return float(fft_length / peak_index), confidence
    return spacing_y, confidence_y


def _dark_components(
    binary: np.ndarray,
    x_offset: int,
    y_offset: int,
) -> tuple[_DarkComponent, ...]:
    """Return isolated component masks and global boxes from a pulse search crop."""

    labels, count = ndimage.label(binary, np.ones((3, 3), dtype=np.uint8))
    components = []
    for index in range(1, count + 1):
        ys, xs = np.nonzero(labels == index)
        if xs.size < 10:
            continue
        local_left = int(xs.min())
        local_top = int(ys.min())
        local_right = int(xs.max() + 1)
        local_bottom = int(ys.max() + 1)
        components.append(
            _DarkComponent(
                area=int(xs.size),
                left=local_left + x_offset,
                top=local_top + y_offset,
                right=local_right + x_offset,
                bottom=local_bottom + y_offset,
                mask=labels[local_top:local_bottom, local_left:local_right] == index,
            )
        )
    return tuple(components)


def _maximum_vertical_run(binary: np.ndarray, minimum_run: int) -> int:
    """Measure a calibration step from the modal long vertical-edge length."""

    runs = []
    for column in range(binary.shape[1]):
        rows = np.flatnonzero(binary[:, column])
        if rows.size == 0:
            continue
        breaks = np.flatnonzero(np.diff(rows) > 1)
        starts = np.concatenate(([0], breaks + 1))
        stops = np.concatenate((breaks + 1, [rows.size]))
        runs.append(int(np.max(stops - starts)))
    if not runs:
        return 0
    sustained = tuple(run for run in runs if run >= minimum_run)
    if not sustained:
        return max(runs)
    values, counts = np.unique(np.asarray(sustained, dtype=np.int64), return_counts=True)
    maximum_count = int(np.max(counts))
    return int(np.min(values[counts == maximum_count]))


def _calibration_step_height(
    binary: np.ndarray,
    grid_spacing_y_px: float,
) -> float:
    """Measure platform-center displacement, falling back to vertical-edge length."""

    # Step 1. Measure the vertical stroke as a fallback when the horizontal lines are unclear.
    edge_height = float(
        _maximum_vertical_run(
            binary,
            minimum_run=max(5, round(0.8 * grid_spacing_y_px)),
        )
    )

    # Step 2. Find rows with enough ink to form a horizontal line.
    row_counts = np.sum(binary, axis=1)
    platform_threshold = max(6, round(0.15 * binary.shape[1]))
    platform_rows = np.flatnonzero(row_counts >= platform_threshold)
    if platform_rows.size < 2:
        return edge_height

    # Step 3. Group adjacent rows so a thick stroke counts as one line.
    groups = np.split(
        platform_rows,
        np.flatnonzero(np.diff(platform_rows) > 1) + 1,
    )
    if len(groups) < 2:
        return edge_height

    # Step 4. Use the distance between line centers only if it agrees with the vertical stroke.
    platform_height = float(np.mean(groups[-1]) - np.mean(groups[0]))
    if platform_height < max(4.0, 0.35 * grid_spacing_y_px):
        return edge_height
    if abs(edge_height - platform_height) > max(6.0, 0.5 * grid_spacing_y_px):
        return edge_height
    return platform_height


def _detect_pulse_height(
    gray: np.ndarray,
    calibration_line: OCRLine,
    grid_spacing_y_px: float,
) -> float | None:
    """Measure the rectangular calibration pulse immediately above an mV label."""

    left, top, right, bottom = calibration_line.box
    text_width = max(8.0, right - left)
    text_height = max(4.0, bottom - top)
    text_center = (left + right) / 2.0
    x0 = max(0, round(left - 0.8 * text_width))
    x1 = min(gray.shape[1], round(right + 0.5 * text_width))
    y0 = max(0, round(top - max(2.0 * text_width, 10.0 * grid_spacing_y_px)))
    y1 = min(gray.shape[0], max(y0 + 1, round(top + 0.45 * text_height)))
    components = _dark_components(gray[y0:y1, x0:x1] < 130, x0, y0)
    candidates = []
    for component in components:
        area = component.area
        comp_left = component.left
        comp_top = component.top
        comp_right = component.right
        comp_bottom = component.bottom
        width = comp_right - comp_left
        pulse_height = _calibration_step_height(
            component.mask,
            grid_spacing_y_px,
        )
        bottom_gap = top - comp_bottom
        center_distance = abs((comp_left + comp_right) / 2.0 - text_center)
        horizontal_overlap = max(0.0, min(comp_right, right) - max(comp_left, left))
        if width < max(12.0, 0.25 * text_width):
            continue
        if pulse_height < max(5.0, 0.35 * grid_spacing_y_px):
            continue
        if bottom_gap < -0.5 * text_height or bottom_gap > max(
            1.5 * grid_spacing_y_px,
            0.8 * text_width,
        ):
            continue
        if center_distance > 1.1 * text_width:
            continue
        score = bottom_gap + 0.08 * center_distance - 0.002 * area
        horizontally_aligned = horizontal_overlap >= min(
            0.20 * text_width,
            0.40 * width,
        )
        candidates.append(
            (
                score,
                float(pulse_height),
                comp_top < top,
                horizontally_aligned,
            )
        )
    if not candidates:
        return None
    aligned = tuple(candidate for candidate in candidates if candidate[3])
    above_label = tuple(candidate for candidate in aligned if candidate[2])
    selected = min(above_label or aligned or tuple(candidates))
    return selected[1]


def _assign_calibration_lines(
    leads: tuple[_LeadCandidate, ...],
    lines: tuple[OCRLine, ...],
) -> tuple[OCRLine | None, ...]:
    """Assign at most one detected mV label within each ordered lead band."""

    calibration_lines = tuple(line for line in lines if _parse_mv(line.text) is not None)
    if not leads:
        return ()
    lead_centers = tuple(lead.center_y for lead in leads)
    boundaries = tuple(
        (upper + lower) / 2.0
        for upper, lower in zip(lead_centers, lead_centers[1:], strict=False)
    )
    assigned = []
    for lead_index, lead in enumerate(leads):
        band_top = boundaries[lead_index - 1] if lead_index > 0 else float("-inf")
        band_bottom = boundaries[lead_index] if lead_index < len(boundaries) else float("inf")
        choices = tuple(
            line
            for line in calibration_lines
            if band_top <= line.center_y < band_bottom
        )
        if not choices:
            assigned.append(None)
            continue
        assigned.append(
            max(
                choices,
                key=lambda line: (
                    line.confidence,
                    -abs(line.center_y - lead.center_y),
                ),
            )
        )
    return tuple(assigned)


def _reconcile_calibration_lines(
    assignments: tuple[tuple[OCRLine | None, ...], ...],
) -> tuple[OCRLine | None, ...]:
    """Choose each mV label by multi-preprocessing majority and then confidence."""

    if not assignments:
        return ()
    reconciled = []
    for lead_index in range(len(assignments[0])):
        candidates = tuple(
            assignment[lead_index]
            for assignment in assignments
            if assignment[lead_index] is not None
        )
        if not candidates:
            reconciled.append(None)
            continue
        values = tuple(_parse_mv(candidate.text) for candidate in candidates)
        value_counts = {
            value: values.count(value)
            for value in values
            if value is not None
        }
        maximum_count = max(value_counts.values())
        winning_values = {
            value for value, count in value_counts.items() if count == maximum_count
        }
        primary_value = values[0]
        selected_value = (
            primary_value
            if primary_value in winning_values
            else max(winning_values, key=lambda value: value_counts[value])
        )
        reconciled.append(
            max(
                (
                    candidate
                    for candidate, value in zip(candidates, values, strict=True)
                    if value == selected_value
                ),
                key=lambda candidate: candidate.confidence,
            )
        )
    return tuple(reconciled)


def _reference_crop(page: PageGeometry) -> tuple[Image.Image, str]:
    """Select a content-located label/calibration region or retain the complete image."""

    image = page.image
    try:
        box = reference_region(page)
    except (CalibrationError, WaveformExtractionError):
        return image, "complete uploaded image"
    if box == (0, 0, image.width, image.height):
        return image, "complete uploaded image"
    description = (
        "content above detected signal panel"
        if box[1] > 0
        else "content left of detected waveforms"
    )
    return image.crop(box), description


class ReferenceOCR:
    """Run automatic local OCR and pulse calibration without persistent result caching."""

    def __init__(self) -> None:
        """Load the packaged RapidOCR models for repeated session inference."""

        ort.disable_telemetry_events()
        self._engine = RapidOCR(params={"Global.log_level": "error"})

    def analyze(
        self,
        image: Image.Image,
        *,
        expected_count: int | None = None,
    ) -> ReferenceAnalysis:
        """Detect ordered lead configurations and per-lead mV scales from one image."""

        return self.for_page(PageGeometry(image))(expected_count=expected_count)

    def for_page(self, page: PageGeometry) -> Callable[..., ReferenceAnalysis]:
        """Prepare the reference once, then scan bands for any requested lead count."""
        crop, description = _reference_crop(page)
        preflight_scale = min(1.0, _REFERENCE_PREFLIGHT_WIDTH_PX / crop.width)
        preflight_crop = crop
        if preflight_scale < 1.0:
            preflight_crop = crop.resize(
                (
                    round(crop.width * preflight_scale),
                    round(crop.height * preflight_scale),
                ),
                Image.Resampling.LANCZOS,
            )
        preflight_lines = _ocr_lines(self._engine(preflight_crop))
        if not _has_reference_evidence(preflight_lines):
            empty = ReferenceAnalysis(
                leads=(),
                region_description=description,
                grid_spacing_y_px=None,
                grid_confidence=None,
                raw_text="\n".join(line.text for line in preflight_lines),
            )
            return lambda *, expected_count=None: empty
        lines = preflight_lines if preflight_scale == 1.0 else _ocr_lines(self._engine(crop))
        gray = np.asarray(crop.convert("L"), dtype=np.uint8)
        grid = _estimate_reference_grid_y(gray.astype(np.float64))

        @cache
        def read_band(top: int, bottom: int, right: int, scale: int) -> tuple[OCRLine, ...]:
            # Count hints can request the very same strip. Keep OCR local to this crop.
            band = crop.crop((0, top, right, bottom)).resize(
                (right * scale, (bottom - top) * scale), Image.Resampling.LANCZOS,
            )
            if scale == 4:
                band = band.convert("L").point(lambda value: 0 if value < 190 else 255)
            return _ocr_lines(self._engine(band), scale=scale, y_offset=top)

        return partial(self._analyze_bands, crop, description, gray, grid, lines, read_band)

    def _analyze_bands(
        self,
        crop: Image.Image,
        description: str,
        gray: np.ndarray,
        grid: tuple[float | None, float | None],
        initial_lines: tuple[OCRLine, ...],
        read_band: Callable[[int, int, int, int], tuple[OCRLine, ...]],
        *,
        expected_count: int | None = None,
    ) -> ReferenceAnalysis:
        """Keep each candidate's extra OCR lines independent of the other passes."""

        # Step 1. Use the grid measured in the reference region for amplitude calibration.
        grid_spacing, grid_confidence = grid
        lines = list(initial_lines)
        inferred_count = expected_count
        if inferred_count is None:
            inferred_count = len(_select_leads(_lead_candidates(initial_lines), None))

        # Step 2. Read each expected label band at higher resolution.
        band_count = inferred_count if inferred_count in LABEL_BAND_CENTERS else None
        band_bounds = []
        if band_count is not None:
            for center in LABEL_BAND_CENTERS[band_count]:
                top = max(0, round(crop.height * (center - 0.11)))
                bottom = min(crop.height, round(crop.height * (center + 0.13)))
                band_bounds.append((top, bottom))
                lines.extend(read_band(top, bottom, crop.width, 2))

        def read_labels():
            normalized = _deduplicate_lines(tuple(lines))
            selected = _select_leads(_lead_candidates(normalized), expected_count)
            return normalized, selected

        # Step 3. Merge duplicate readings and retry missing lead names at a larger scale.
        normalized_lines, selected_leads = read_labels()
        if band_count is not None and len(selected_leads) < band_count:
            for top, bottom in band_bounds:
                lines.extend(read_band(top, bottom, crop.width, 4))
            normalized_lines, selected_leads = read_labels()

        # Step 4. Match voltage labels to leads by vertical position and retry incomplete matches.
        primary_calibration_lines = _assign_calibration_lines(selected_leads, normalized_lines)
        if band_count is not None and sum(line is not None for line in primary_calibration_lines) < band_count:
            calibration_right = min(crop.width, _REFERENCE_PREFLIGHT_WIDTH_PX)
            calibration_bounds = tuple(
                (
                    max(0, round(crop.height * (center - 0.08))),
                    min(crop.height, round(crop.height * (center + 0.18))),
                )
                for center in LABEL_BAND_CENTERS[band_count]
            )
            for top, bottom in calibration_bounds:
                lines.extend(read_band(top, bottom, calibration_right, 4))
            normalized_lines, selected_leads = read_labels()
            primary_calibration_lines = _assign_calibration_lines(selected_leads, normalized_lines)
        primary_values = tuple(
            _parse_mv(line.text) if line is not None else None
            for line in primary_calibration_lines
        )

        # Step 5. Recheck ambiguous or inconsistent voltage readings in tighter crops.
        should_verify_calibration = bool(primary_values) and (
            any(value is None for value in primary_values)
            or len(set(primary_values)) > 1
            or primary_values[0] != 1.0
        )
        calibration_assignments = [primary_calibration_lines]
        if should_verify_calibration and any(
            line is not None for line in primary_calibration_lines
        ):
            verified_lines = tuple(
                line for line in primary_calibration_lines if line is not None
            )
            label_height = max(line.box[3] - line.box[1] for line in verified_lines)
            label_left = max(0, round(min(line.box[0] for line in verified_lines) - label_height))
            label_right = min(
                crop.width,
                round(max(line.box[2] for line in verified_lines) + label_height),
            )
            verification_strip = crop.crop((label_left, 0, label_right, crop.height)).resize(
                ((label_right - label_left) * 4, crop.height * 4),
                Image.Resampling.LANCZOS,
            )
            for threshold in (190, 230):
                binary_strip = verification_strip.convert("L").point(
                    lambda value, cutoff=threshold: 0 if value < cutoff else 255
                )
                verification_lines = _ocr_lines(
                    self._engine(binary_strip),
                    scale=4.0,
                    x_offset=label_left,
                )
                calibration_assignments.append(
                    _assign_calibration_lines(
                        selected_leads,
                        _deduplicate_lines(verification_lines),
                    )
                )

        # Step 6. Resolve conflicting readings before measuring the pulse next to each label.
        calibration_lines = _reconcile_calibration_lines(
            tuple(calibration_assignments)
        )
        leads = []
        for lead, calibration_line in zip(selected_leads, calibration_lines, strict=True):
            calibration_mv = _parse_mv(calibration_line.text) if calibration_line else None
            pulse_height = (
                _detect_pulse_height(gray, calibration_line, grid_spacing)
                if calibration_line is not None and grid_spacing is not None
                else None
            )

            # Step 7. Divide the labeled voltage by the pulse height in grid divisions.
            mv_per_grid = (
                calibration_mv * grid_spacing / pulse_height
                if calibration_mv is not None
                and grid_spacing is not None
                and pulse_height is not None
                else None
            )
            leads.append(
                ReferenceLead(
                    name=lead.name,
                    calibration_mv=calibration_mv,
                    pulse_height_px=pulse_height,
                    mv_per_grid=mv_per_grid,
                    label_confidence=lead.confidence,
                    calibration_confidence=(
                        calibration_line.confidence if calibration_line is not None else None
                    ),
                )
            )
        return ReferenceAnalysis(
            leads=tuple(leads),
            region_description=description,
            grid_spacing_y_px=grid_spacing,
            grid_confidence=grid_confidence,
            raw_text="\n".join(line.text for line in normalized_lines),
        )


def apply_reference(
    result: DigitizationResult,
    reference: ReferenceAnalysis,
) -> DigitizationResult:
    """Apply ordered reference labels and complete per-lead mV calibration to a result."""

    if len(reference.leads) != len(result.leads):
        raise LeadCountMismatchError(
            f"The EGM contains {len(result.leads)} leads, but the reference contains "
            f"{len(reference.leads)} leads."
        )
    named_leads = tuple(
        replace(lead, name=reference_lead.name)
        for lead, reference_lead in zip(result.leads, reference.leads, strict=True)
    )
    if not reference.calibration_complete:
        return replace(result, leads=named_leads)
    scales = tuple(lead.mv_per_grid for lead in reference.leads)
    calibrated_leads = tuple(
        replace(lead, amplitude_grid=lead.amplitude_grid * float(scale))
        for lead, scale in zip(named_leads, scales, strict=True)
    )
    return replace(
        result,
        leads=calibrated_leads,
        amplitude_unit="mV",
        amplitude_calibrated=True,
        lead_mv_per_grid=scales,
    )

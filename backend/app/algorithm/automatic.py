"""Automatic uploaded-document classification, OCR, digitization, and reference pairing."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import partial

import numpy as np
from PIL import Image

from .content_locator import PageGeometry
from .digitizer import digitize_recording
from .models import DigitizationError, DigitizationResult, LeadCountMismatchError
from .pdf_panels import PdfPanel, digitize_report_page, pdf_page_templates
from .reference import ReferenceAnalysis, ReferenceOCR, apply_reference
from .uploads import UploadedSource, load_uploaded_image, uploaded_page_count


@dataclass(frozen=True, slots=True)
class AutomaticPage:
    """Hold one automatically detected EGM page and its interpreted reference state."""

    page_number: int
    image: Image.Image
    result: DigitizationResult
    reference: ReferenceAnalysis | None
    reference_source: str | None
    warning: str | None
    pdf_panels: tuple[PdfPanel, ...] = ()
    panel_warning: str | None = None
    pdf_groups: tuple[DigitizationResult, ...] = ()
    primary_group_index: int = 0
    part_number: int | None = None
    part_count: int = 1
    summary_preview: bool = False


@dataclass(frozen=True, slots=True)
class DocumentAnalysis:
    """Collect all digitizable pages and non-fatal page-classification messages."""

    source: UploadedSource
    pages: tuple[AutomaticPage, ...]
    detected_reference: ReferenceAnalysis | None
    ignored_pages: tuple[str, ...]


def _apply_embedded_reference(
    result: DigitizationResult,
    reference: ReferenceAnalysis,
) -> tuple[DigitizationResult, str | None]:
    """Apply an embedded reference or return a clear lead-count mismatch warning."""

    if not reference.has_reference:
        return result, None
    try:
        updated = apply_reference(result, reference)
    except LeadCountMismatchError as error:
        return result, str(error)
    if not reference.calibration_complete:
        return updated, "Lead names were detected, but complete mV calibration was not found."
    return updated, None


def _page_warning(panel_warning: str | None, reference_warning: str | None) -> str | None:
    return " ".join(part for part in (panel_warning, reference_warning) if part) or None


def recording_parts(page: AutomaticPage) -> tuple[AutomaticPage, ...]:
    """Expose every continuous part without assigning another source page number."""
    if len(page.pdf_groups) <= 1:
        return (page,)
    parts = []
    for index, group in enumerate(page.pdf_groups):
        part = replace(page, pdf_groups=(), part_number=index + 1, part_count=len(page.pdf_groups))
        if index == page.primary_group_index:
            parts.append(part)
            continue
        reference = page.reference
        if reference is None or len(reference.leads) != len(group.leads):
            parts.append(replace(part, result=group, reference=None, reference_source=None, warning=page.panel_warning))
            continue
        if not np.isclose(group.grid_spacing_y_px, page.result.grid_spacing_y_px, rtol=.03):
            # Names can be shared by the same lead configuration, but a different grid
            # does not establish the same mV conversion.
            reference = replace(reference, leads=tuple(replace(lead, mv_per_grid=None) for lead in reference.leads))
        result, warning = _apply_embedded_reference(group, reference)
        parts.append(replace(part, result=result, reference=reference,
                             warning=_page_warning(page.panel_warning, warning)))
    return tuple(parts)


def _reference_signature(reference: ReferenceAnalysis) -> tuple[str, ...]:
    """Return the ordered lead configuration used to detect document conflicts."""

    return tuple(lead.name for lead in reference.leads)


def _reference_quality(reference: ReferenceAnalysis) -> tuple[int, float]:
    """Rank same-configuration references by calibrated leads and OCR confidence."""

    calibrated = sum(lead.mv_per_grid is not None for lead in reference.leads)
    confidence = sum(lead.label_confidence for lead in reference.leads)
    return calibrated, confidence


def _document_reference_map(
    candidates: list[ReferenceAnalysis],
) -> dict[int, ReferenceAnalysis]:
    """Choose one unambiguous best reference for each lead count in a document."""

    grouped: dict[int, dict[tuple[str, ...], list[ReferenceAnalysis]]] = {}
    for reference in candidates:
        if not reference.has_reference:
            continue
        grouped.setdefault(len(reference.leads), {}).setdefault(
            _reference_signature(reference), []
        ).append(reference)
    selected: dict[int, ReferenceAnalysis] = {}
    for lead_count, configurations in grouped.items():
        if len(configurations) != 1:
            continue
        references = next(iter(configurations.values()))
        selected[lead_count] = max(references, key=_reference_quality)
    return selected


def _propagate_document_references(
    pages: list[AutomaticPage],
    candidates: list[ReferenceAnalysis],
) -> tuple[AutomaticPage, ...]:
    """Apply unambiguous same-count references to compatible pages in one PDF."""

    references_by_count = _document_reference_map(candidates)
    updated_pages = []
    for page in pages:
        candidate = None if page.summary_preview else references_by_count.get(len(page.result.leads))
        if candidate is None:
            updated_pages.append(page)
            continue
        if page.reference is not None and page.reference.calibration_complete:
            updated_pages.append(page)
            continue
        if (
            page.reference is not None
            and _reference_signature(page.reference) != _reference_signature(candidate)
        ):
            updated_pages.append(page)
            continue
        if (
            page.reference is not None
            and _reference_quality(page.reference) >= _reference_quality(candidate)
        ):
            updated_pages.append(page)
            continue
        result, warning = _apply_embedded_reference(page.result, candidate)
        updated_pages.append(
            replace(
                page,
                result=result,
                reference=candidate,
                reference_source="document",
                warning=_page_warning(page.panel_warning, warning),
            )
        )
    return tuple(updated_pages)


def _reference_reader(
    ocr: ReferenceOCR, image: Image.Image, page: PageGeometry | None = None,
) -> Callable[..., ReferenceAnalysis]:
    """Share measurements with the built-in reader while respecting custom analyzers."""
    if type(ocr) is ReferenceOCR:
        return ocr.for_page(page or PageGeometry(image))
    return partial(ocr.analyze, image)


def analyze_document(
    source: UploadedSource,
    ocr: ReferenceOCR,
    lead_count_hint: int | None = None,
) -> DocumentAnalysis:
    """Classify and digitize every page, using a supplied reference count when needed."""

    # Step 1. Check the optional lead count before decoding the document.
    if lead_count_hint not in {None, 2, 4}:
        raise ValueError("lead_count_hint must be 2, 4, or None.")

    pages = []
    ignored = []
    reference_candidates: list[ReferenceAnalysis] = []
    page_count = uploaded_page_count(source)
    is_pdf = source.record.file_type == "pdf"

    # Step 2. Read the PDF headings and chart positions once for the whole document.
    templates = pdf_page_templates(source.data) if is_pdf else {}

    # Step 3. Decode each page and share its geometry across detection and reference reading.
    for page_number in range(1, page_count + 1):
        image = load_uploaded_image(source, page_number=page_number)
        page = PageGeometry(image)
        panels, panel_warning = (), None
        groups, primary_index = (), 0
        try:
            # Step 4. Use the report layout when recognized and the general detector otherwise.
            if page_number in templates:
                stack = digitize_report_page(
                    page, source.record.path.name, lead_count_hint, templates[page_number],
                )
                groups, primary_index = stack.groups, stack.primary_index
                panels, panel_warning = stack.panels, stack.warning
                result = groups[primary_index]
            else:
                result = digitize_recording(page, source.record.path.name, lead_count_hint, is_pdf=is_pdf)
        except DigitizationError as error:
            ignored.append(f"Page {page_number}: {error}")
            continue

        # Step 5. Skip voltage calibration for previews whose scale differs from the full recording.
        template = templates.get(page_number)
        if template and template.summary:
            reference = ReferenceAnalysis((), "summary preview", None, None, "")
        else:
            reference = _reference_reader(ocr, image, page)(expected_count=len(result.leads))

        # Step 6. Attach the embedded reference and keep any warnings with the page.
        updated, warning = _apply_embedded_reference(result, reference)
        if reference.has_reference:
            reference_candidates.append(reference)
        pages.append(
            AutomaticPage(
                page_number=page_number,
                image=image,
                result=updated,
                reference=reference if reference.has_reference else None,
                reference_source="embedded" if reference.has_reference else None,
                warning=_page_warning(panel_warning, warning),
                pdf_panels=panels,
                panel_warning=panel_warning,
                pdf_groups=groups if len(groups) > 1 else (),
                primary_group_index=primary_index,
                summary_preview=bool(template and template.summary),
            )
        )

    # Step 7. Share compatible references across pages and retain the reasons for skipped pages.
    propagated_pages = _propagate_document_references(pages, reference_candidates)
    detected_reference = (
        max(
            reference_candidates,
            key=lambda candidate: (len(candidate.leads), *_reference_quality(candidate)),
        )
        if reference_candidates
        else None
    )
    return DocumentAnalysis(
        source=source,
        pages=propagated_pages,
        detected_reference=detected_reference,
        ignored_pages=tuple(ignored),
    )


def _uploaded_reference_quality(
    reference: ReferenceAnalysis,
    expected_count: int | None,
) -> tuple[int, int, int, float]:
    """Rank candidates by calibration, intrinsic lead count, expected count, and confidence."""

    return (
        int(reference.calibration_complete),
        len(reference.leads),
        int(expected_count is not None and len(reference.leads) == expected_count),
        _reference_quality(reference)[1],
    )


def analyze_reference_upload(
    source: UploadedSource,
    ocr: ReferenceOCR,
    expected_count: int | None = None,
) -> ReferenceAnalysis:
    """Find a fully calibrated reference using unhinted and targeted local OCR passes."""

    if expected_count not in {None, 2, 4}:
        raise ValueError("expected_count must be 2, 4, or None.")

    best: ReferenceAnalysis | None = None
    requested_counts = (None, 2, 4) if expected_count is None else (None, expected_count)
    for page_number in range(1, uploaded_page_count(source) + 1):
        image = load_uploaded_image(source, page_number=page_number)
        scan = _reference_reader(ocr, image)
        for requested_count in requested_counts:
            analysis = scan(expected_count=requested_count)
            if analysis.has_reference and (
                best is None
                or _uploaded_reference_quality(analysis, expected_count)
                > _uploaded_reference_quality(best, expected_count)
            ):
                best = analysis
            if (
                requested_count is None
                and expected_count is not None
                and len(analysis.leads) == expected_count
                and analysis.calibration_complete
            ):
                break
    if best is None:
        raise ValueError("No supported EGM lead configuration was detected in the reference upload.")
    if not best.calibration_complete:
        calibrated = sum(lead.mv_per_grid is not None for lead in best.leads)
        raise ValueError(
            "The reference contains supported lead labels, but complete mV calibration "
            f"was measured for only {calibrated} of {len(best.leads)} leads."
        )
    return best


def attach_reference(
    page: AutomaticPage,
    reference: ReferenceAnalysis,
) -> AutomaticPage:
    """Attach a supplemental reference and enforce exact top-to-bottom lead-count matching."""

    if not reference.calibration_complete:
        raise ValueError("A supplemental reference must provide complete mV calibration.")
    if page.summary_preview:
        return page
    result = apply_reference(page.result, reference)
    return replace(
        page,
        result=result,
        reference=reference,
        reference_source="supplemental upload",
        warning=page.panel_warning,
    )

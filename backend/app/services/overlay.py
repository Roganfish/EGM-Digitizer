"""Draw the extracted traces over the uploaded source page."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import ImageDraw

from app.algorithm.automatic import AutomaticPage
from app.algorithm.uploads import load_uploaded_image

from .records import ProcessedDocument


TRACE_COLORS = ("#0891b2", "#4f46e5", "#0f9f6e", "#d97706")


def render_source_overlay(page: AutomaticPage, document: ProcessedDocument) -> bytes:
    """Render the detected ROI and extracted lead centerlines over the source page."""

    source_image = (
        load_uploaded_image(document.source, page_number=page.page_number, mode="RGB")
        if document.source is not None
        else page.image
    )
    overlay = source_image.convert("RGB").copy()
    draw = ImageDraw.Draw(overlay)
    line_width = max(2, overlay.width // 2000)
    is_pdf = Path(document.source_name).suffix.casefold() == ".pdf"
    for position, (lead, color) in enumerate(
        zip(page.result.leads, TRACE_COLORS, strict=False),
        start=1,
    ):
        points = list(zip(lead.trace.columns_px.tolist(), lead.trace.rows_px.tolist()))
        stops = (*lead.trace.panel_starts[1:], len(points))
        for start, stop in zip(lead.trace.panel_starts, stops, strict=True):
            if stop - start > 1:
                draw.line(points[start:stop], fill=color, width=line_width)
        label_left = int(lead.trace.columns_px[0]) if is_pdf else page.result.roi_box[0]
        label_x = max(4, label_left + 6)
        label_y = max(4, min(overlay.height - 17, page.result.lead_band_centers_px[position - 1] - 8))
        draw.rounded_rectangle(
            (label_x, label_y, label_x + 25, label_y + 15),
            radius=3,
            fill=color,
        )
        draw.text((label_x + 5, label_y + 2), f"L{position}", fill="white")
    boxes = page.result.panel_rois or (page.result.roi_box,)
    if is_pdf:
        boxes = tuple((min(lefts), top, right, bottom) for lefts, (_, top, right, bottom)
                      in zip(page.result.trace_panel_lefts(), boxes, strict=True))
    for roi_box in boxes:
        draw.rectangle(roi_box, outline="#155eef", width=line_width)
    buffer = BytesIO()
    overlay.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()

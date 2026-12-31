"""Matching OCR text to lead names and millivolt labels, and applying a reference."""

from __future__ import annotations

import numpy as np
import pytest

from app.algorithm.lead_vocabulary import MIN_MATCH_SCORE, canonicalize_lead_label
from app.algorithm.models import LeadCountMismatchError
from app.algorithm.reference import ReferenceAnalysis, ReferenceLead, _parse_mv, apply_reference

from .test_exporters import lead, result


@pytest.mark.parametrize(
    "text, label",
    [
        ("EGM1: Atip to Aring", "EGM1: Atip to Aring"),
        ("egm3 RVtip to RVring", "EGM3: RVtip to RVring"),
        ("EGM2:Can to RVcoi1", "EGM2: Can to RVcoil"),
    ],
)
def test_matches_lead_labels_despite_ocr_slips(text, label):
    name, score, _margin = canonicalize_lead_label(text)
    assert name == label and score >= MIN_MATCH_SCORE


def test_unrelated_text_scores_below_the_threshold():
    assert canonicalize_lead_label("V-V Interval (ms)")[1] < MIN_MATCH_SCORE


@pytest.mark.parametrize(
    "text, millivolts",
    [("(1 mV)", 1.0), ("(0.5 mV)", 0.5), ("0,5mV", 0.5), ("2 mv", 2.0), ("10 mV", 10.0), ("1 my", 1.0),
     ("A-A (ms)", None), ("25 mm/s", None), ("500 mV", None), ("0 mV", None)],
)
def test_reads_millivolt_labels(text, millivolts):
    assert _parse_mv(text) == millivolts


def reference(*scales: float | None) -> ReferenceAnalysis:
    leads = tuple(ReferenceLead(f"EGM{i}: x", 1.0, 20.0, scale, 1.0, 1.0) for i, scale in enumerate(scales, 1))
    return ReferenceAnalysis(leads, "test", 10.0, 1.0, "")


UNCALIBRATED = result(lead(1, [1, 2], "Lead01"), lead(2, [1, 2], "Lead02"), unit="grid_division")


def test_complete_reference_converts_each_lead_to_millivolts():
    applied = apply_reference(UNCALIBRATED, reference(0.5, 2.0))
    assert applied.amplitude_unit == "mV"
    assert np.allclose(applied.leads[0].amplitude_grid, [0.5, 1.0])
    assert np.allclose(applied.leads[1].amplitude_grid, [2.0, 4.0])


def test_partial_reference_names_leads_but_stays_in_grid_divisions():
    applied = apply_reference(UNCALIBRATED, reference(0.5, None))
    assert applied.amplitude_unit == "grid_division"
    assert [item.name for item in applied.leads] == ["EGM1: x", "EGM2: x"]
    assert np.allclose(applied.leads[0].amplitude_grid, [1, 2])


def test_lead_count_must_match():
    with pytest.raises(LeadCountMismatchError):
        apply_reference(UNCALIBRATED, reference(0.5))

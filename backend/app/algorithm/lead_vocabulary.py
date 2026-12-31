"""Validated lead-configuration vocabulary and tolerant OCR text matching."""

from __future__ import annotations

from difflib import SequenceMatcher
import re
import unicodedata


# Step 1. Set the minimum match score and the margin over the next best label.
MIN_MATCH_SCORE = 0.72
MIN_MATCH_MARGIN = 0.035
LABEL_BAND_CENTERS = {
    2: (0.16, 0.42),
    4: (0.17, 0.33, 0.50, 0.67),
}
LABEL_VOCABULARY = (
    "EGM1: Atip to Aring",
    "EGM1: RVtip to RVring",
    "EGM2: Can to RVcoil",
    "EGM2: RVcoil to SVC",
    "EGM2: RVtip to RVring",
    "EGM2: Vtip to Vring",
    "EGM3: LV1 to LV2",
    "EGM3: LV1 to RVcoil",
    "EGM3: LV2 to RVcoil",
    "EGM3: LV3 to RVcoil",
    "EGM3: LV4 to RVcoil",
    "EGM3: LVring to RVcoil",
    "EGM3: LVtip to RVcoil",
    "EGM3: RVtip to RVcoil",
    "EGM3: RVtip to RVring",
    "LECG: Can to Aring",
    "LECG: Can to RVcoil",
    "LECG: Can to SVC",
    "LECG: RVcoil to Aring",
    "LECG: RVcoil to SVC",
)


# Step 2. Normalize punctuation and spacing before comparing OCR text.
def _comparison_key(value: str) -> str:
    """Normalize OCR punctuation, spacing, case, and accidental accent marks."""

    plain = "".join(
        character
        for character in unicodedata.normalize("NFKD", value)
        if not unicodedata.combining(character)
    )
    alphanumeric = re.sub(r"[^a-z0-9]+", " ", plain.casefold())
    return " ".join(alphanumeric.split())


# Step 3. Rank the possible lead names and return the best match with its margin.
def canonicalize_lead_label(raw_text: str) -> tuple[str, float, float]:
    """Return the best vocabulary label, its score, and its second-place margin."""

    source_key = _comparison_key(raw_text)
    ranked = sorted(
        (
            SequenceMatcher(None, source_key, _comparison_key(label)).ratio(),
            label,
        )
        for label in LABEL_VOCABULARY
    )
    best_score, best_label = ranked[-1]
    return best_label, best_score, best_score - ranked[-2][0]

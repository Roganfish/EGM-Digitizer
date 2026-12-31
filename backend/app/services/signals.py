"""Prepare display waveforms from reconstructed results."""

from __future__ import annotations

from math import ceil

import numpy as np

from app.algorithm.models import DigitizationResult
from app.schemas import SignalSeries


def signal_series(result: DigitizationResult,
    lead_index: int,
    max_points: int,
) -> SignalSeries:
    """Downsample one lead for display using bucket extrema to retain sharp EGM events."""

    lead = result.leads[lead_index]
    time_s = lead.time_s
    amplitude = lead.amplitude_grid
    if amplitude.size > max_points:
        bucket_width = max(1, ceil(amplitude.size / max(1, max_points // 2)))
        indexes: list[int] = [0]
        for start in range(0, amplitude.size, bucket_width):
            stop = min(amplitude.size, start + bucket_width)
            bucket = amplitude[start:stop]
            indexes.extend((start + int(np.argmin(bucket)), start + int(np.argmax(bucket))))
        indexes.append(amplitude.size - 1)
        selected = np.asarray(sorted(set(indexes)), dtype=np.int64)
        time_s = time_s[selected]
        amplitude = amplitude[selected]
    return SignalSeries(
        index=lead_index,
        name=lead.name,
        unit=result.amplitude_unit,
        fs_hz=lead.fs_hz,
        original_samples=int(lead.amplitude_grid.size),
        displayed_samples=int(amplitude.size),
        time_s=time_s.astype(float).tolist(),
        amplitude=amplitude.astype(float).tolist(),
    )

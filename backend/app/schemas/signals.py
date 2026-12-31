"""Display waveforms sent to the browser."""

from __future__ import annotations

from pydantic import BaseModel


class SignalSeries(BaseModel):
    """Return one display-optimized lead waveform without altering exports."""

    index: int
    name: str
    unit: str
    fs_hz: int
    original_samples: int
    displayed_samples: int
    time_s: list[float]
    amplitude: list[float]


class SignalResponse(BaseModel):
    """Return one page's selected display waveforms and timing contract."""

    source_name: str
    page_number: int
    seconds_per_grid: float
    series: list[SignalSeries]

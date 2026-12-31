"""Digitize synthetic strips drawn from a known waveform and compare with the truth."""

from __future__ import annotations

import numpy as np
from PIL import Image, ImageDraw
import pytest

from app.algorithm.digitizer import digitize_image

FIRST_COLUMN, WIDTH, HEIGHT = 40, 1200, 480


def wave(grids: np.ndarray, lead: int) -> np.ndarray:
    """Amplitude in grid squares: a flat baseline with sharp spikes and slower bumps."""

    phase = (grids + 7 * lead) % 25.0
    spike = np.interp(phase, [0, 4, 5, 6.5, 8, 25], [0, 0, 6, -3, 0, 0])
    bump = np.where((phase >= 12) & (phase <= 20), 1.5 * np.sin(np.pi * (phase - 12) / 8), 0.0)
    return spike + bump


def strip(grid: int) -> Image.Image:
    """A dot-grid page with two leads, `grid` pixels to the small square."""

    image = Image.new("L", (WIDTH, HEIGHT), 255)
    draw = ImageDraw.Draw(image)
    for y in range(0, HEIGHT, 5 * grid):
        for x in range(0, WIDTH, grid):
            draw.point((x, y), fill=100)
    for x in range(0, WIDTH, 5 * grid):
        for y in range(0, HEIGHT, grid):
            draw.point((x, y), fill=100)
    columns = np.arange(FIRST_COLUMN, WIDTH - FIRST_COLUMN)
    for lead, baseline in enumerate((120, 320)):
        rows = baseline - grid * wave((columns - FIRST_COLUMN) / grid, lead)
        draw.line(list(zip(columns.tolist(), rows.tolist())), fill=0, width=1)
    return image


@pytest.mark.parametrize("grid", [6, 8, 10])
def test_recovers_grid_duration_and_waveform(grid):
    result = digitize_image(strip(grid), "synthetic.png", trim_endpoints=False)

    assert result.grid_spacing_x_px == pytest.approx(grid, abs=0.05)
    assert result.grid_spacing_y_px == pytest.approx(grid, abs=0.05)
    assert result.amplitude_unit == "grid_division"
    assert len(result.leads) == 2
    duration = (WIDTH - 2 * FIRST_COLUMN - 1) / grid * 0.04  # 0.04 s to the square at 25 mm/s
    for index, lead in enumerate(result.leads):
        assert lead.time_s[0] == 0
        assert np.allclose(np.diff(lead.time_s), 1 / 500)
        assert lead.time_s[-1] == pytest.approx(duration, abs=0.005)
        error = lead.amplitude_grid - wave(lead.time_s / 0.04, index)
        error -= np.median(error)  # the zero level is arbitrary
        assert np.sqrt(np.mean(error**2)) < 0.1  # in grid squares
        assert np.abs(error).max() < 0.4

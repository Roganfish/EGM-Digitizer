"""Export settings, packaging, and display downsampling."""

from __future__ import annotations

from io import BytesIO
from zipfile import ZipFile

import pytest

from app.services.exports import package_download, seconds_per_grid, validate_export_settings
from app.services.signals import signal_series

from .test_exporters import lead, result


def test_sweep_speed_sets_the_time_per_square():
    assert seconds_per_grid(25) == pytest.approx(0.04)
    assert seconds_per_grid(50) == pytest.approx(0.02)
    for bad in (0, 1001, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            seconds_per_grid(bad)


@pytest.mark.parametrize(
    "rate, formats", [(0, {"csv"}), (20_001, {"csv"}), (500, set()), (500, {"xlsx"})]
)
def test_rejects_bad_export_settings(rate, formats):
    with pytest.raises(ValueError):
        validate_export_settings(rate, frozenset(formats), 25)


def test_one_file_is_sent_as_is_and_several_are_zipped():
    single = package_download((("a.csv", b"1"),), "pack")
    assert (single.filename, single.media_type) == ("a.csv", "text/csv")
    several = package_download((("a.csv", b"1"), ("a.hea", b"2")), "pack")
    assert several.filename == "pack.zip"
    assert ZipFile(BytesIO(several.data)).namelist() == ["a.csv", "a.hea"]


def test_downsampling_for_display_keeps_spikes_and_ends():
    values = [0.0] * 10_000
    values[1234], values[8765] = 7.0, -7.0
    series = signal_series(result(lead(1, values, "a")), 0, max_points=500)
    assert series.original_samples == 10_000
    assert series.displayed_samples <= 500
    assert max(series.amplitude) == 7.0 and min(series.amplitude) == -7.0
    assert series.time_s[0] == 0 and series.time_s[-1] == pytest.approx(9999 / 500)

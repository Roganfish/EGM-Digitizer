"""Resampling and the CSV, MAT, and WFDB files."""

from __future__ import annotations

import csv
from io import BytesIO, StringIO

import numpy as np
import pytest
from scipy.io import loadmat

from app.algorithm.exporters import export_result_bytes, resample_result, select_result_lead
from app.algorithm.models import DigitizationResult, LeadSignal, TraceCoordinates


def lead(index: int, values: list[float], name: str) -> LeadSignal:
    samples = np.asarray(values, dtype=float)
    trace = TraceCoordinates(np.arange(samples.size), np.zeros(samples.size))
    return LeadSignal(index, name, np.arange(samples.size) / 500, samples, 500, trace)


def result(*leads: LeadSignal, unit: str = "mV") -> DigitizationResult:
    calibrated = unit == "mV"
    return DigitizationResult(
        source_name="report.pdf", layout_id="test", image_width=10, image_height=10,
        roi_box=(0, 0, 10, 10), leads=leads, output_fs_hz=500, effective_pixel_rate_hz=250.0,
        amplitude_unit=unit, calibration_mode="test", grid_spacing_x_px=10.0,
        grid_detection_confidence=None, grid_spacing_y_px=10.0, vertical_grid_detection_confidence=None,
        amplitude_calibrated=calibrated, lead_mv_per_grid=tuple(1.0 if calibrated else None for _ in leads),
        lead_band_centers_px=tuple(5 for _ in leads), waveform_box_px=(0, 0, 10, 10),
    )


RAMP = result(lead(1, [0, 1, 2, 3, 4], "EGM1: Atip to Aring"), lead(2, [0, -1.5, -3], "Lead02"))


def test_resampling_keeps_the_values_on_a_straight_line():
    doubled = resample_result(RAMP, 1000)
    assert doubled.output_fs_hz == 1000
    assert doubled.leads[0].time_s[-1] == pytest.approx(0.008)
    assert doubled.leads[0].amplitude_grid == pytest.approx(np.arange(9) / 2)


def test_doubling_the_sweep_speed_halves_the_duration():
    faster = resample_result(RAMP, 500, seconds_per_grid=0.02)  # 50 mm/s
    assert faster.leads[0].time_s[-1] == pytest.approx(0.004)
    assert faster.leads[0].amplitude_grid == pytest.approx([0, 2, 4])


@pytest.mark.parametrize("rate, seconds", [(0, 0.04), (500, 0), (500, float("nan"))])
def test_resampling_rejects_bad_settings(rate, seconds):
    with pytest.raises(ValueError):
        resample_result(RAMP, rate, seconds)


def test_csv_pads_the_shorter_lead_with_nan():
    rows = list(csv.reader(StringIO(export_result_bytes(RAMP).csv_bytes.decode())))
    assert rows[0] == ["time_s", "Lead01: Atip to Aring", "Lead02"]
    assert len(rows) == 6
    assert rows[-1] == ["0.0080000000000000002", "4", "NaN"]


def test_mat_file_holds_signals_time_rate_and_unit():
    data = loadmat(BytesIO(export_result_bytes(RAMP, include_mat=True).mat_bytes))
    assert data["signals"].shape == (5, 2)
    assert data["time"].shape == (5, 1)
    assert data["fs"].item() == 500
    assert data["amplitude_unit"].item() == "mV"


def test_wfdb_digital_values_convert_back_to_the_signal():
    bundle = export_result_bytes(RAMP, stem="my record.1")
    header = bundle.wfdb_header_bytes.decode().splitlines()
    assert bundle.wfdb_data_filename == "my_record_1.dat"
    assert header[0] == "my_record_1 2 500 5"
    digital = np.frombuffer(bundle.wfdb_data_bytes, dtype="<i2").reshape(5, 2)
    for column, line in enumerate(header[1:]):
        gain = float(line.split()[2].split("(")[0])
        stored = digital[:, column]
        valid = stored != -32768  # WFDB's marker for a missing sample
        assert stored[valid] / gain == pytest.approx(RAMP.leads[column].amplitude_grid, abs=1e-3)
        assert int(line.split()[5]) == stored[0]
        checksum = int(stored.astype(np.int64).sum()) % 65536
        assert int(line.split()[6]) % 65536 == checksum
    assert (digital[3:, 1] == -32768).all()


def test_selecting_one_lead():
    only = select_result_lead(RAMP, 1)
    assert [item.name for item in only.leads] == ["Lead02"]
    with pytest.raises(IndexError):
        select_result_lead(RAMP, 2)


def test_unit_and_calibration_flag_must_agree():
    broken = result(lead(1, [0, 1], "a"), unit="grid_division")
    object.__setattr__(broken, "amplitude_calibrated", True)
    with pytest.raises(ValueError):
        export_result_bytes(broken)

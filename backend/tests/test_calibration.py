"""Tests for same-wheel dual-gauge conversion fitting."""

import math

import pytest

from src.domain import calibration
from tests.fixtures import NEW_INTERCEPT, NEW_SLOPE, calibration_pairs


def test_fit_recovers_known_linear_relationship():
    fit = calibration.fit_conversion(calibration_pairs())
    assert fit["paired_readings"] == 24
    # old = (new - intercept) / slope of the new-on-old generator.
    assert math.isclose(fit["slope"], NEW_SLOPE, rel_tol=0.02)
    assert math.isclose(fit["intercept"], NEW_INTERCEPT, abs_tol=0.15)
    assert fit["fitting_mae"] < 0.1


def test_convert_round_trips_reading():
    fit = calibration.fit_conversion(calibration_pairs())
    converted = calibration.convert(fit["slope"], fit["intercept"], 3.0)
    expected = fit["slope"] * 3.0 + fit["intercept"]
    assert math.isclose(converted, expected, rel_tol=1e-9)


def test_holdout_folds_leave_each_shift_out_once():
    records = calibration_pairs()
    folds = calibration.holdout_folds(records)
    shifts = sorted({row["shift_id"] for row in records})
    assert [fold["held_out_shift"] for fold in folds] == shifts
    # Each fold trains on 18 pairs from the other three shifts.
    assert all(fold["training_paired_readings"] == 18 for fold in folds)
    assert len({fold["slope"] for fold in folds}) > 1


def test_holdout_requires_two_shifts():
    single_shift = [row for row in calibration_pairs() if row["shift_id"] == "shift-1"]
    with pytest.raises(ValueError, match="At least two shifts"):
        calibration.holdout_folds(single_shift)


def test_constant_new_reading_rejected():
    rows = [
        {"id": "a", "shift_id": "s1", "old_reading": 1.0, "new_reading": 2.0},
        {"id": "b", "shift_id": "s2", "old_reading": 1.5, "new_reading": 2.0},
    ]
    with pytest.raises(ValueError, match="must vary"):
        calibration.fit_conversion(rows)

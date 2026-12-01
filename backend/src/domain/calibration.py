"""Gauge replacement calibration.

When the lateral run-out gauge (横摆表) is replaced, the new gauge's reading
must be converted back onto the old gauge's scale before the original
bench-time model can be reused. Each calibration record holds the *same
wheel's* simultaneous readings on both gauges, so the conversion is a paired
linear fit::

    old_reading = slope * new_reading + intercept

For every shift a hold-out conversion is fitted without that shift's records
("每次留一班不用"), matching the leave-one-shift-out reservation policy.
"""

import numpy as np

from src.domain.numeric import number


def _linear_fit(new_values, old_values):
    """Ordinary least squares for old = slope * new + intercept."""
    new_values = np.asarray(new_values, dtype=float)
    old_values = np.asarray(old_values, dtype=float)
    if new_values.shape != old_values.shape or new_values.size < 2:
        raise ValueError("A gauge conversion needs at least two paired readings.")
    if np.ptp(new_values) == 0.0:
        raise ValueError("New gauge readings must vary to fit a conversion.")
    slope, intercept = np.polyfit(new_values, old_values, 1)
    if not np.isfinite(slope) or not np.isfinite(intercept):
        raise ValueError("The gauge conversion fit produced non-finite coefficients.")
    return number(slope), number(intercept)


def fit_conversion(records):
    """Fit one conversion over paired calibration records."""
    slope, intercept = _linear_fit(
        [row["new_reading"] for row in records],
        [row["old_reading"] for row in records],
    )
    converted = [number(slope * row["new_reading"] + intercept) for row in records]
    residuals = [
        number(conv - row["old_reading"]) for conv, row in zip(converted, records)
    ]
    mae = number(np.mean(np.abs(residuals)))
    return {
        "slope": slope,
        "intercept": intercept,
        "paired_readings": len(records),
        "fitting_mae": mae,
        "record_ids": sorted(row["id"] for row in records),
    }


def convert(slope, intercept, new_reading):
    return number(slope * new_reading + intercept)


def holdout_folds(records):
    """Leave-one-shift-out conversion fits.

    Returns one fold per shift. Each fold is fitted on every other shift and
    keeps the held-out shift identified so that downstream reservation
    re-estimation can attribute that shift's tickets to the fold that never
    saw its calibration data.
    """
    shifts = sorted({row["shift_id"] for row in records})
    if len(shifts) < 2:
        raise ValueError("At least two shifts of paired readings are required for leave-one-shift-out fits.")
    folds = []
    for held_out in shifts:
        training = [row for row in records if row["shift_id"] != held_out]
        fit = fit_conversion(training)
        folds.append({
            "held_out_shift": held_out,
            "slope": fit["slope"],
            "intercept": fit["intercept"],
            "fitting_mae": fit["fitting_mae"],
            "training_paired_readings": fit["paired_readings"],
        })
    return folds

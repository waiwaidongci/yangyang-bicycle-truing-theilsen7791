"""Deterministic synthetic records for voucher recompute tests."""

import numpy as np

from src.domain.algorithm import INPUTS


# New gauge reads slightly higher than the old one with a fixed offset.
NEW_SLOPE = 1.08
NEW_INTERCEPT = 0.35


def _minutes(row, rng):
    return (
        6.0
        + 4.5 * row["lateral_mm"]
        + 2.4 * row["radial_mm"]
        + 0.4 * row["tension_cv_pct"]
        + 5.0 * row["deep_rim"]
        + rng.normal(0, 1.4)
    )


def old_completed_tickets(seed=7301, n=48):
    """Old-gauge completed tickets, enough to refit the original model."""
    rng = np.random.default_rng(seed)
    rows = []
    for index in range(n):
        lateral = round(float(rng.uniform(0.6, 5.2)), 3)
        row = {
            "id": f"old-{index + 1:03d}",
            "fleet_id": f"fleet-{index % 3 + 1}",
            "shift_id": f"shift-{index % 4 + 1}",
            "lateral_mm": lateral,
            "radial_mm": round(float(rng.uniform(0.5, 4.6)), 3),
            "tension_cv_pct": round(float(rng.uniform(6, 36)), 2),
            "deep_rim": int(index % 5 == 0),
        }
        row["actual_minutes"] = round(float(_minutes(row, rng)), 2)
        rows.append(row)
    return rows


def calibration_pairs(seed=8122):
    """Same-wheel paired readings across four shifts."""
    rng = np.random.default_rng(seed)
    rows = []
    for shift in range(1, 5):
        for index in range(6):
            old_reading = round(float(rng.uniform(0.7, 5.0)), 3)
            # Invert new = slope * old + intercept to build a consistent pair.
            new_reading = round((old_reading - NEW_INTERCEPT) / NEW_SLOPE + rng.normal(0, 0.02), 3)
            rows.append({
                "id": f"cal-s{shift}-{index + 1}",
                "shift_id": f"shift-{shift}",
                "old_reading": old_reading,
                "new_reading": new_reading,
            })
    return rows


def post_repair_tickets(seed=9417):
    """Post-gauge-replacement tickets: actuals large enough to create overtime."""
    rng = np.random.default_rng(seed)
    rows = []
    for index in range(24):
        shift = f"shift-{index % 4 + 1}"
        fleet = f"fleet-{index % 3 + 1}"
        old_lateral = round(float(rng.uniform(1.0, 4.8)), 3)
        new_lateral = round(NEW_SLOPE * old_lateral + NEW_INTERCEPT + rng.normal(0, 0.03), 3)
        row = {
            "id": f"post-{index + 1:03d}",
            "fleet_id": fleet,
            "shift_id": shift,
            "lateral_mm_new": new_lateral,
            "radial_mm": round(float(rng.uniform(0.6, 4.4)), 3),
            "tension_cv_pct": round(float(rng.uniform(7, 34)), 2),
            "deep_rim": int(index % 6 == 0),
        }
        # Add a systematic overrun so reservations genuinely time out.
        equivalent = {**row, "lateral_mm": old_lateral}
        base = _minutes(equivalent, rng)
        row["actual_minutes"] = round(float(base + rng.uniform(18, 30)), 2)
        rows.append(row)
    return rows


def assert_inputs_known():
    assert INPUTS == ("lateral_mm", "radial_mm", "tension_cv_pct", "deep_rim")

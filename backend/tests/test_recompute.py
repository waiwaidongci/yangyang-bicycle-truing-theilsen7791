"""Tests for reservation re-estimation and overtime aggregation."""

import math

import pytest

from src.domain import calibration, recompute
from tests.fixtures import (
    calibration_pairs,
    old_completed_tickets,
    post_repair_tickets,
)


@pytest.fixture(scope="module")
def result():
    folds = calibration.holdout_folds(calibration_pairs())
    return recompute.recompute(folds, old_completed_tickets(), post_repair_tickets())


def test_one_fold_per_held_out_shift(result):
    held_out = [fold["held_out_shift"] for fold in result["folds"]]
    assert held_out == ["shift-1", "shift-2", "shift-3", "shift-4"]


def test_original_model_is_refit_on_old_gauge_history(result):
    reference = result["reference_model"]
    assert reference["training_tickets"] == 48
    assert set(reference["coefficients"]) == {
        "lateral_mm", "radial_mm", "tension_cv_pct", "deep_rim",
    }
    assert reference["margin"] >= 0


def test_reservations_are_rounded_up_to_five_minutes(result):
    for fold in result["folds"]:
        for ticket in fold["tickets"]:
            assert ticket["reservation_minutes"] % 5 == 0
            assert ticket["reservation_minutes"] >= ticket["predicted_minutes"]


def test_overtime_is_actual_minus_reestimated_reservation(result):
    for fold in result["folds"]:
        for ticket in fold["tickets"]:
            assert math.isclose(
                ticket["overtime_minutes"],
                ticket["actual_minutes"] - ticket["reservation_minutes"],
                abs_tol=1e-6,
            )


def test_fleet_fold_total_sums_all_shift_tickets(result):
    posts = post_repair_tickets()
    for fold in result["folds"]:
        totals = {}
        for ticket in fold["tickets"]:
            totals[ticket["fleet_id"]] = totals.get(ticket["fleet_id"], 0.0) + ticket["overtime_minutes"]
        for fleet, total in totals.items():
            assert math.isclose(fold["fleet_overtime"][fleet], total, abs_tol=1e-6)
        # Every fleet has tickets in every fold.
        assert set(fold["fleet_overtime"]) == {f"fleet-{i}" for i in (1, 2, 3)}
        assert len(fold["tickets"]) == len(posts)


def test_entitlement_is_floor_of_minimum_fold_total(result):
    for fleet, entitlement in result["entitlements_minutes"].items():
        totals = [fold["fleet_overtime"][fleet] for fold in result["folds"]]
        assert entitlement == max(0, math.floor(min(totals)))
        assert isinstance(entitlement, int)


def test_entitlements_are_whole_minutes_and_non_negative(result):
    assert all(isinstance(value, int) and value >= 0 for value in result["entitlements_minutes"].values())


def test_conversion_keeps_tickets_traceable_to_their_fold(result):
    fold = result["folds"][0]
    for ticket in fold["tickets"]:
        expected = fold["slope"] * ticket["lateral_mm_new"] + fold["intercept"]
        assert math.isclose(ticket["lateral_mm_converted"], expected, abs_tol=1e-6)
        assert {"ticket_id", "shift_id", "fleet_id", "outside_history_range"} <= set(ticket)


def test_recompute_rejects_short_history():
    folds = calibration.holdout_folds(calibration_pairs())
    with pytest.raises(ValueError, match="at least 30"):
        recompute.recompute(folds, old_completed_tickets()[:10], post_repair_tickets())


def test_minimum_fold_total_is_chosen_when_folds_differ():
    # Hand-built folds with deliberately different slopes produce distinct totals;
    # the entitlement must be the floor of the smallest fold total per fleet.
    folds = [
        {"held_out_shift": "shift-1", "slope": 0.90, "intercept": 0.10, "fitting_mae": 0.2},
        {"held_out_shift": "shift-2", "slope": 0.95, "intercept": 0.20, "fitting_mae": 0.1},
        {"held_out_shift": "shift-3", "slope": 1.00, "intercept": 0.30, "fitting_mae": 0.15},
    ]
    result = recompute.recompute(folds, old_completed_tickets(), post_repair_tickets())
    assert len(result["folds"]) == 3
    fold_totals = {
        fleet: [fold["fleet_overtime"][fleet] for fold in result["folds"]]
        for fleet in result["entitlements_minutes"]
    }
    assert any(len(set(totals)) > 1 for totals in fold_totals.values())
    for fleet, totals in fold_totals.items():
        assert result["entitlements_minutes"][fleet] == math.floor(min(totals))


def test_each_fold_records_its_own_conversion_parameters(result):
    for fold in result["folds"]:
        # Tickets under a fold must use that fold's slope/intercept, not a shared one.
        other = [f for f in result["folds"] if f["held_out_shift"] != fold["held_out_shift"]]
        assert any(
            not math.isclose(f["slope"], fold["slope"], abs_tol=1e-12)
            or not math.isclose(f["intercept"], fold["intercept"], abs_tol=1e-12)
            for f in other
        )

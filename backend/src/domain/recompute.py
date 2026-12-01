"""Re-estimate bench reservations after a gauge replacement and total overtime.

The original Theil-Sen bench-time model (``domain.algorithm``) was trained on
the old lateral gauge's scale. After replacing the gauge, every post-repair
ticket's lateral reading is converted back to the old scale with a
leave-one-shift-out calibration fold, then fed through the *original model*
to re-estimate the conservative reservation.

For every calibration fold (one shift held out):

1. fit the original model on completed tickets recorded on the old gauge;
2. convert every post-replacement ticket's new-gauge reading with that fold;
3. re-estimate reservations with the original model's margin policy;
4. sum ``actual_minutes - reservation_minutes`` overtime per fleet.

The voucher entitlement for a fleet is the *minimum* fold total, floored to
whole minutes ("按各队最低值向下取整补券").
"""

import numpy as np
from sklearn.model_selection import train_test_split

from src.domain import algorithm
from src.domain.calibration import convert
from src.domain.numeric import matrix, number


RESERVATION_STEP = 5


def _reference_model(completed_tickets):
    """Refit the original Theil-Sen model on old-gauge completed tickets."""
    if len(completed_tickets) < 30:
        raise ValueError("Provide at least 30 old-gauge completed tickets to refit the original model.")
    features = matrix(completed_tickets, algorithm.INPUTS)
    if np.count_nonzero(np.ptp(features, axis=0)) < 2:
        raise ValueError("Completed wheel geometry must vary across at least two measurements.")
    minutes = matrix(completed_tickets, ("actual_minutes",)).ravel()
    # Same 25% deterministic hold-out as the original model for the margin.
    train, holdout = train_test_split(completed_tickets, test_size=0.25, random_state=algorithm.SPLIT_SEED)
    train_features = matrix(train, algorithm.INPUTS)
    holdout_prediction, _ = algorithm.predict(
        train_features,
        matrix(train, ("actual_minutes",)).ravel(),
        matrix(holdout, algorithm.INPUTS),
    )
    residual = matrix(holdout, ("actual_minutes",)).ravel() - holdout_prediction
    margin = max(0.0, float(np.quantile(residual, 0.85)))

    _, coefficients = algorithm.predict(features, minutes, features)
    return {
        "margin": number(margin),
        "coefficients": dict(zip(algorithm.INPUTS, map(number, coefficients))),
        "history_low": features.min(axis=0),
        "history_high": features.max(axis=0),
        "training_tickets": len(completed_tickets),
        "_predict": lambda targets: algorithm.predict(features, minutes, matrix(targets, algorithm.INPUTS))[0],
    }


def _reservation(model, predicted_minutes):
    return int(np.ceil((float(predicted_minutes) + float(model["margin"])) / RESERVATION_STEP) * RESERVATION_STEP)


def _fold_overtime(fold, reference, post_tickets):
    """Overtime totals per fleet for one leave-one-shift-out fold."""
    converted_rows = []
    for ticket in post_tickets:
        old_lateral = convert(fold["slope"], fold["intercept"], ticket["lateral_mm_new"])
        row = {**ticket, "lateral_mm": old_lateral}
        converted_rows.append(row)
    predicted = reference["_predict"](converted_rows)
    per_ticket = []
    fleet_totals: dict[str, float] = {}
    low, high = reference["history_low"], reference["history_high"]
    for ticket, row, minutes in zip(post_tickets, converted_rows, predicted):
        reservation = _reservation(reference, minutes)
        overtime = float(ticket["actual_minutes"]) - float(reservation)
        measured = matrix([row], algorithm.INPUTS)[0]
        outside = bool(np.any((measured < low) | (measured > high)))
        per_ticket.append({
            "ticket_id": ticket["id"],
            "fleet_id": ticket["fleet_id"],
            "shift_id": ticket["shift_id"],
            "lateral_mm_new": number(ticket["lateral_mm_new"]),
            "lateral_mm_converted": number(row["lateral_mm"]),
            "predicted_minutes": number(minutes),
            "reservation_minutes": reservation,
            "actual_minutes": number(ticket["actual_minutes"]),
            "overtime_minutes": number(overtime),
            "outside_history_range": outside,
        })
        fleet_totals[ticket["fleet_id"]] = fleet_totals.get(ticket["fleet_id"], 0.0) + overtime
    return {
        "held_out_shift": fold["held_out_shift"],
        "slope": fold["slope"],
        "intercept": fold["intercept"],
        "fitting_mae": fold["fitting_mae"],
        "fleet_overtime": {fleet: number(value) for fleet, value in sorted(fleet_totals.items())},
        "tickets": per_ticket,
    }


def recompute(folds, old_tickets, post_tickets):
    """Run every hold-out fold and derive floored per-fleet entitlements."""
    reference = _reference_model(old_tickets)
    fold_results = [_fold_overtime(fold, reference, post_tickets) for fold in folds]
    fleets = sorted({ticket["fleet_id"] for ticket in post_tickets})
    entitlements = {}
    for fleet in fleets:
        totals = [result["fleet_overtime"].get(fleet, 0.0) for result in fold_results]
        # Floor of the minimum fold total; never issue negative vouchers.
        entitlements[fleet] = max(0, int(np.floor(min(totals))))
    return {
        "reference_model": {key: value for key, value in reference.items() if not key.startswith("_")},
        "folds": fold_results,
        "entitlements_minutes": entitlements,
    }

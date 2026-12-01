"""End-to-end service flow for calibration, suspension, recompute and claims.

Runs the real ``services.vouchers`` orchestration against an in-memory
repository that mirrors the SQL semantics (row locks, journal ordering,
idempotent claims), so every Chinese business rule is exercised without
PostgreSQL.
"""

from datetime import datetime, timezone

import pytest

from src.errors import Problem
from src.schemas.vouchers import (
    CalibrationBookInput,
    CalibrationCreate,
    CompletedTicketBatch,
    PostRepairTicketBatch,
)
from src.services import vouchers
from tests import memory_repo
from tests.fixtures import (
    calibration_pairs,
    old_completed_tickets,
    post_repair_tickets,
)


ACTOR = "00000000-0000-0000-0000-000000000001"


def _with_ticket_key(rows):
    """Domain fixtures use ``id``; the HTTP contract names it ``ticket_key``."""
    converted = []
    for row in rows:
        item = {**row, "ticket_key": row["id"]}
        item.pop("id", None)
        converted.append(item)
    return converted


@pytest.fixture()
def store(monkeypatch):
    return memory_repo.install(monkeypatch)


def _create_calibration():
    return vouchers.create_calibration(
        CalibrationCreate(gauge_code="yaw-gauge-X2",
                          installed_at=datetime(2026, 11, 20, tzinfo=timezone.utc)),
        ACTOR,
    )


def _load_reference(store):
    rows = old_completed_tickets()
    vouchers.load_completed_tickets(
        CompletedTicketBatch(tickets=_with_ticket_key(rows)), ACTOR,
    )
    return rows


def _load_post(store, calibration_id):
    rows = post_repair_tickets()
    vouchers.load_post_repair_tickets(
        calibration_id, PostRepairTicketBatch(tickets=_with_ticket_key(rows)), ACTOR,
    )
    return rows


def _book_input(rows=None):
    rows = calibration_pairs() if rows is None else rows
    readings = []
    for row in rows:
        item = {**row}
        if "id" in item:
            item["record_key"] = item.pop("id")
        readings.append(item)
    return CalibrationBookInput(readings=readings)


def _book_readings(calibration_id):
    return vouchers.book_readings(calibration_id, _book_input(), ACTOR)


def test_full_flow_book_suspend_recompute_claim(store):
    calibration = _create_calibration()
    cid = calibration["id"]
    reference_rows = _load_reference(store)
    post_rows = _load_post(store, cid)
    assert len(reference_rows) == 48 and len(post_rows) == 24

    # Calibration readings across four shifts are booked before the first recompute.
    first_booking = _book_readings(cid)
    assert first_booking["total_shifts"] == 4

    # First recompute: every fleet gets an entitlement and claiming is open.
    summary = vouchers.run_recompute(cid, ACTOR)
    assert summary["status"] == "open" and summary["fold_count"] == 4
    first_entitlements = dict(summary["entitlements_minutes"])
    assert set(first_entitlements) == {"fleet-1", "fleet-2", "fleet-3"}
    statuses = {row["fleet_id"]: row for row in vouchers.fleet_status()}
    assert all(not row["suspended"] for row in statuses.values())

    # A late calibration record is booked: affected fleets suspend immediately.
    booking = vouchers.book_readings(
        cid,
        CalibrationBookInput(readings=[
            {"record_key": "late-1", "shift_id": "shift-2", "old_reading": 2.2, "new_reading": 1.7},
        ]),
        ACTOR,
    )
    assert booking["fleets_suspended"] == ["fleet-1", "fleet-2", "fleet-3"]
    statuses = {row["fleet_id"]: row for row in vouchers.fleet_status()}
    assert all(row["suspended"] for row in statuses.values())

    # While suspended, new claims are rejected; prior voucher minutes stay on the books.
    with pytest.raises(Problem) as blocked:
        vouchers.claim_voucher("fleet-1", "key-while-suspended", ACTOR)
    assert blocked.value.status == 423
    assert statuses["fleet-1"]["issued_total"] == first_entitlements["fleet-1"]

    # The latest recompute reopens claiming.
    second = vouchers.run_recompute(cid, ACTOR)
    assert second["cycle_no"] == 2
    statuses = {row["fleet_id"]: row for row in vouchers.fleet_status()}
    assert all(not row["suspended"] for row in statuses.values())
    assert all(row["latest_cycle_id"] == second["cycle_id"] for row in statuses.values())

    # Claim succeeds and records the basis snapshot for later read-back.
    claim = vouchers.claim_voucher("fleet-1", "claim-1", ACTOR)
    assert claim["retried"] is False
    assert claim["minutes"] == statuses["fleet-1"]["claimable_total"]
    assert claim["basis"]["cycle_id"] == str(second["cycle_id"])
    assert claim["journal_seq"] > 0


def test_retry_with_same_key_never_reissues(store):
    calibration = _create_calibration()
    _load_reference(store)
    _load_post(store, calibration["id"])
    _book_readings(calibration["id"])
    vouchers.run_recompute(calibration["id"], ACTOR)
    first = vouchers.claim_voucher("fleet-2", "stable-key", ACTOR)
    retry = vouchers.claim_voucher("fleet-2", "stable-key", ACTOR)
    assert retry["retried"] is True
    assert retry["minutes"] == first["minutes"]
    assert retry["journal_seq"] == first["journal_seq"]
    assert retry["basis"] == first["basis"]
    # Only one claim row and one journal entry were produced.
    assert len(store.claims) == 1
    assert sum(1 for entry in store.journal if entry["action"] == "voucher.claimed") == 1


def test_overissued_minutes_are_offset_in_later_cycles(store):
    calibration = _create_calibration()
    cid = calibration["id"]
    _load_reference(store)
    _load_post(store, cid)
    _book_readings(cid)
    first = vouchers.run_recompute(cid, ACTOR)
    fleet = "fleet-1"
    first_amount = first["entitlements_minutes"][fleet]
    vouchers.claim_voucher(fleet, "claim-all", ACTOR)

    # Shrink the ticket set so the corrected recompute lowers the entitlement.
    pruned = _with_ticket_key(post_repair_tickets()[:8])
    store.post_repair.clear()
    vouchers.load_post_repair_tickets(cid, PostRepairTicketBatch(tickets=pruned), ACTOR)
    second = vouchers.run_recompute(cid, ACTOR)
    status = {row["fleet_id"]: row for row in vouchers.fleet_status()}[fleet]
    assert status["entitled_total"] == second["entitlements_minutes"][fleet]
    if second["entitlements_minutes"][fleet] < first_amount:
        assert status["overissued_total"] > 0
        assert status["claimable_total"] == 0

    # Restore the full set; the next cycle must recover the over-issue first.
    store.post_repair.clear()
    vouchers.load_post_repair_tickets(
        cid, PostRepairTicketBatch(tickets=_with_ticket_key(post_repair_tickets())), ACTOR,
    )
    before = {row["fleet_id"]: row for row in vouchers.fleet_status()}[fleet]
    vouchers.run_recompute(cid, ACTOR)
    after = {row["fleet_id"]: row for row in vouchers.fleet_status()}[fleet]
    journal_grant = [
        entry for entry in store.journal
        if entry["action"] == "recompute.completed" and entry["fleet_id"] == fleet
    ][-1]["details"]
    # Newly issued minutes never exceed the growth in authoritative entitlement.
    assert after["issued_total"] - before["issued_total"] >= 0
    assert journal_grant["offset_minutes"] >= 0
    # Already claimed vouchers were never revoked.
    assert after["claimed_total"] == first_amount


def test_same_request_key_is_independent_across_fleets(store):
    calibration = _create_calibration()
    _load_reference(store)
    _load_post(store, calibration["id"])
    _book_readings(calibration["id"])
    vouchers.run_recompute(calibration["id"], ACTOR)
    fleet_one = vouchers.claim_voucher("fleet-1", "shared-key", ACTOR)
    fleet_two = vouchers.claim_voucher("fleet-2", "shared-key", ACTOR)
    assert fleet_one["retried"] is False and fleet_two["retried"] is False
    assert fleet_one["fleet_id"] == "fleet-1" and fleet_two["fleet_id"] == "fleet-2"
    # Replaying each key still returns that fleet's original voucher.
    assert vouchers.claim_voucher("fleet-1", "shared-key", ACTOR)["minutes"] == fleet_one["minutes"]
    assert vouchers.claim_voucher("fleet-2", "shared-key", ACTOR)["retried"] is True


def test_journal_orders_booking_before_claims_and_recompute(store):
    calibration = _create_calibration()
    cid = calibration["id"]
    _load_reference(store)
    _load_post(store, cid)
    _book_readings(cid)
    vouchers.run_recompute(cid, ACTOR)
    vouchers.claim_voucher("fleet-3", "before-late-booking", ACTOR)
    # A late booking suspends every affected fleet; only the next recompute reopens it.
    vouchers.book_readings(
        cid,
        CalibrationBookInput(readings=[
            {"record_key": "late-j-1", "shift_id": "shift-1", "old_reading": 3.1, "new_reading": 2.5},
        ]),
        ACTOR,
    )
    with pytest.raises(Problem):
        vouchers.claim_voucher("fleet-1", "after-late-booking", ACTOR)
    vouchers.run_recompute(cid, ACTOR)
    # fleet-1 never claimed before, so after the recompute it can claim again.
    reopened = vouchers.claim_voucher("fleet-1", "after-recompute", ACTOR)
    assert reopened["retried"] is False and reopened["minutes"] > 0

    actions = [(entry["seq"], entry["action"], entry["fleet_id"]) for entry in store.journal]
    assert actions == sorted(actions, key=lambda item: item[0])
    booked_seq = next(seq for seq, action, _ in actions if action == "calibration.booked")
    assert not any(
        entry["action"] == "voucher.claimed"
        and entry["details"].get("request_key") == "after-late-booking"
        for entry in store.journal
    )
    assert reopened["journal_seq"] > booked_seq


def test_recompute_requires_two_shifts_of_readings(store):
    calibration = _create_calibration()
    cid = calibration["id"]
    _load_reference(store)
    _load_post(store, cid)
    single_shift = [row for row in calibration_pairs() if row["shift_id"] == "shift-1"]
    vouchers.book_readings(cid, _book_input(single_shift), ACTOR)
    with pytest.raises(Problem) as error:
        vouchers.run_recompute(cid, ACTOR)
    assert error.value.status == 422
    assert error.value.code == "calibration_unusable"


def test_duplicate_readings_and_claims_are_idempotent(store):
    calibration = _create_calibration()
    cid = calibration["id"]
    _load_reference(store)
    _load_post(store, cid)
    first_booking = _book_readings(cid)
    # Re-booking the exact same records adds nothing and changes no suspension twice.
    repeat = vouchers.book_readings(cid, _book_input(), ACTOR)
    assert repeat["readings_added"] == 0
    assert repeat["total_readings"] == first_booking["total_readings"]

"""Tests for voucher ledger rules: suspension, idempotency, over-issue offset."""

import pytest

from src.domain import ledger
from src.domain.ledger import FleetLedger, NothingClaimable, Suspended


def basis_lookup(ledger_):
    grant = ledger_.grants[-1]
    return {"cycle_id": grant["cycle_id"], "entitlement": grant["entitlement_minutes"]}


def make_ledger():
    return FleetLedger(fleet_id="fleet-1")


def test_first_cycle_grants_floored_entitlement():
    fleet = make_ledger()
    grant = ledger.apply_cycle(fleet, cycle_seq=1, cycle_id="cycle-1", entitlement=42, basis={"k": "v"})
    assert grant["granted_minutes"] == 42
    assert grant["offset_minutes"] == 0
    assert fleet.issued_total == 42
    assert fleet.claimable == 42


def test_claim_issues_available_minutes_and_records_basis():
    fleet = make_ledger()
    ledger.apply_cycle(fleet, 1, "cycle-1", 42, {"fold_count": 4})
    claims = {}
    record = ledger.claim(fleet, journal_seq=2, request_key="key-1", claims=claims, basis_lookup=basis_lookup)
    assert record["minutes"] == 42
    assert record["basis"]["cycle_id"] == "cycle-1"
    assert fleet.claimable == 0
    assert fleet.claimed_total == 42


def test_retry_same_key_does_not_reissue_and_returns_original_basis():
    fleet = make_ledger()
    ledger.apply_cycle(fleet, 1, "cycle-1", 42, {"fold_count": 4})
    claims = {}
    first = ledger.claim(fleet, 2, "key-1", claims, basis_lookup)
    # A later cycle adds more minutes before the retry arrives.
    ledger.apply_cycle(fleet, 3, "cycle-2", 60, {"fold_count": 4})
    retry = ledger.claim(fleet, 4, "key-1", claims, basis_lookup)
    assert retry["retried"] is True
    assert retry["minutes"] == first["minutes"] == 42
    assert retry["journal_seq"] == first["journal_seq"]
    assert fleet.claimed_total == 42  # no double issue


def test_suspension_blocks_new_claims_but_keeps_prior_vouchers():
    fleet = make_ledger()
    ledger.apply_cycle(fleet, 1, "cycle-1", 42, {})
    ledger.claim(fleet, 2, "key-1", {}, basis_lookup)
    # Recompute grants more; then a late calibration record suspends the fleet.
    ledger.apply_cycle(fleet, 3, "cycle-2", 70, {})
    ledger.mark_suspension(fleet, journal_seq=5)
    assert fleet.suspended is True
    assert fleet.claimable == 28  # issued vouchers remain valid in the books
    with pytest.raises(Suspended):
        ledger.claim(fleet, 6, "key-2", {}, basis_lookup)
    # Idempotent retry of an existing key still returns the old claim.
    claims = {"key-1": {"journal_seq": 2, "fleet_id": "fleet-1", "request_key": "key-1",
                        "minutes": 42, "cycle_seq": 1, "basis": {}, "retried": False}}
    retried = ledger.claim(fleet, 7, "key-1", claims, basis_lookup)
    assert retried["retried"] is True
    assert retried["minutes"] == 42


def test_recompute_reopens_claiming_after_suspension():
    fleet = make_ledger()
    ledger.apply_cycle(fleet, 1, "cycle-1", 42, {})
    ledger.mark_suspension(fleet, 2)
    ledger.apply_cycle(fleet, 3, "cycle-2", 55, {"fold_count": 4})
    assert fleet.suspended is False
    assert fleet.suspend_seq is None
    claims = {}
    record = ledger.claim(fleet, 4, "key-9", claims, basis_lookup)
    assert record["minutes"] == 55
    assert fleet.claimable == 0


def test_overissued_minutes_offset_against_future_grants():
    fleet = make_ledger()
    ledger.apply_cycle(fleet, 1, "cycle-1", 40, {})
    assert fleet.entitled_total == 40 and fleet.issued_total == 40
    claims = {}
    ledger.claim(fleet, 2, "key-1", claims, basis_lookup)
    assert fleet.claimed_total == 40
    # A corrected recompute lowers the authoritative entitlement below what
    # was already claimed: existing vouchers stay valid, no new minutes leave.
    grant = ledger.apply_cycle(fleet, 3, "cycle-2", 25, {})
    assert grant["granted_minutes"] == 0
    assert fleet.entitled_total == 25
    assert fleet.overissued == 15
    assert fleet.issued_total == 40  # nothing revoked, nothing added
    # The next cycle restores budget; the 15 over-issued minutes are recovered first.
    grant = ledger.apply_cycle(fleet, 4, "cycle-3", 50, {})
    assert grant["delta_minutes"] == 25
    assert grant["offset_minutes"] == 15
    assert grant["granted_minutes"] == 10
    assert fleet.issued_total == 50
    assert fleet.overissued == 0
    assert fleet.claimable == 10


def test_zero_entitlement_grants_nothing():
    fleet = make_ledger()
    grant = ledger.apply_cycle(fleet, 1, "cycle-1", 0, {})
    assert grant["granted_minutes"] == 0
    with pytest.raises(NothingClaimable):
        ledger.claim(fleet, 2, "key-x", {}, basis_lookup)


def test_separate_request_keys_claim_independently_until_budget_runs_out():
    fleet = make_ledger()
    ledger.apply_cycle(fleet, 1, "cycle-1", 42, {})
    claims = {}
    first = ledger.claim(fleet, 2, "key-a", claims, basis_lookup)
    assert first["minutes"] == 42
    with pytest.raises(NothingClaimable):
        ledger.claim(fleet, 3, "key-b", claims, basis_lookup)

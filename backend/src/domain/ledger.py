"""Pure ledger arithmetic for make-up-time vouchers.

Vouchers are issued in whole minutes per recompute *cycle*. A fleet's
position is the running difference between the entitlements the latest
cycles awarded and the minutes it has already claimed:

* previously issued vouchers stay valid forever ("领过的券照用");
* when a recompute lowers an entitlement, the over-issued minutes are
  recovered by offsetting them against every later grant
  ("多发的从该队以后补券里扣");
* a claim is idempotent: retries with the same key never issue twice
  ("重试不重复发券") and each claim keeps the basis snapshot used at issue
  ("凭券回读当时依据").

These functions take plain state and return new state so every rule is
testable without a database.
"""

from dataclasses import dataclass, field
from typing import Any


@dataclass
class FleetLedger:
    fleet_id: str
    suspended: bool = False
    # Monotonic sequence of the journal entry that last changed suspension.
    suspend_seq: int | None = None
    # Sequence of the latest completed recompute affecting this fleet.
    latest_cycle_seq: int | None = None
    # Latest recompute's authoritative cumulative entitlement for the fleet.
    entitled_total: int = 0
    # Cumulative minutes actually made available; never decreases because
    # vouchers already handed out stay valid.
    issued_total: int = 0
    # Cumulative minutes handed out.
    claimed_total: int = 0
    grants: list[dict[str, Any]] = field(default_factory=list)

    @property
    def overissued(self) -> int:
        """Minutes claimed beyond the latest authoritative entitlement."""
        return max(0, self.claimed_total - self.entitled_total)

    @property
    def claimable(self) -> int:
        """Minutes still available to claim (old vouchers remain valid)."""
        return max(0, self.issued_total - self.claimed_total)


def apply_cycle(ledger: FleetLedger, cycle_seq: int, cycle_id: str, entitlement: int, basis: dict) -> dict:
    """Apply a recompute's authoritative cumulative entitlement.

    A recompute covers the whole known ticket set for the gauge era, so its
    floored per-fleet number is the fleet's cumulative authoritative total.
    Already claimed vouchers are never revoked. If the corrected entitlement
    sits below what was claimed, those over-issued minutes are recovered by
    offsetting them against the new minutes this cycle would otherwise add.
    """
    if entitlement < 0:
        raise ValueError("Entitlement minutes cannot be negative.")
    delta = max(0, entitlement - ledger.entitled_total)
    offset = min(delta, ledger.overissued)
    effective_grant = delta - offset
    ledger.grants.append({
        "cycle_seq": cycle_seq,
        "cycle_id": cycle_id,
        "entitlement_minutes": entitlement,
        "delta_minutes": delta,
        "offset_minutes": offset,
        "granted_minutes": effective_grant,
        "basis": basis,
    })
    ledger.entitled_total = entitlement
    ledger.issued_total += effective_grant
    ledger.latest_cycle_seq = cycle_seq
    ledger.suspended = False
    ledger.suspend_seq = None
    return ledger.grants[-1]


def mark_suspension(ledger: FleetLedger, journal_seq: int) -> None:
    """Pause claiming the moment a late calibration record is booked."""
    ledger.suspended = True
    ledger.suspend_seq = journal_seq


def claim(ledger: FleetLedger, journal_seq: int, request_key: str, claims: dict[str, dict], basis_lookup) -> dict:
    """Claim currently available minutes once per idempotency key."""
    existing = claims.get(request_key)
    if existing is not None:
        # Retry: return the original claim unchanged, never issue twice.
        return {**existing, "retried": True}
    if ledger.suspended:
        raise Suspended(ledger.fleet_id, ledger.suspend_seq)
    amount = ledger.claimable
    if amount <= 0:
        raise NothingClaimable(ledger.fleet_id)
    record = {
        "journal_seq": journal_seq,
        "fleet_id": ledger.fleet_id,
        "request_key": request_key,
        "minutes": amount,
        "cycle_seq": ledger.latest_cycle_seq,
        "basis": basis_lookup(ledger),
        "retried": False,
    }
    claims[request_key] = record
    ledger.claimed_total += amount
    return record


class LedgerError(Exception):
    pass


class Suspended(LedgerError):
    def __init__(self, fleet_id, suspend_seq):
        super().__init__(f"Fleet {fleet_id} voucher claiming is suspended pending recompute.")
        self.fleet_id = fleet_id
        self.suspend_seq = suspend_seq


class NothingClaimable(LedgerError):
    def __init__(self, fleet_id):
        super().__init__(f"Fleet {fleet_id} has no claimable voucher minutes.")
        self.fleet_id = fleet_id

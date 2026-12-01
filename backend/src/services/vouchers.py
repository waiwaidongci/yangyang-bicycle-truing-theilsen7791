"""Transactional orchestration of calibration, recompute and voucher claims."""

from src.database import pool
from src.domain import calibration, ledger as ledger_domain, recompute
from src.errors import Problem
from src.models import audit, vouchers
from src.domain.ledger import FleetLedger, NothingClaimable, Suspended


def create_calibration(data, actor_id):
    with pool.connection() as conn:
        existing = vouchers.get_calibration_by_code(conn, data.gauge_code)
        if existing is not None:
            raise Problem(409, "calibration_exists", "That gauge code already has a calibration era.")
        record = vouchers.create_calibration(conn, data.gauge_code, data.installed_at, actor_id)
        audit.record(conn, actor_id, "calibration.created", record["id"], {"gauge_code": data.gauge_code})
    return {**record, "reading_count": 0, "shift_count": 0}


def _calibration_or_404(conn, calibration_id, lock=False):
    record = vouchers.get_calibration(conn, calibration_id, lock=lock)
    if record is None:
        raise Problem(404, "calibration_missing", "Calibration era was not found.")
    return record


def book_readings(calibration_id, data, actor_id):
    rows = [row.model_dump() for row in data.readings]
    with pool.connection() as conn:
        _calibration_or_404(conn, calibration_id, lock=True)
        inserted = vouchers.add_readings(conn, calibration_id, rows, actor_id)
        # Affected fleets are those with post-repair tickets under this gauge.
        affected = vouchers.affected_fleets(conn, calibration_id)
        if inserted:
            seq = None
            for fleet_id in affected:
                vouchers.upsert_fleet(conn, fleet_id)
                seq = vouchers.journal_insert(
                    conn, "calibration.booked", fleet_id, actor_id,
                    {"calibration_id": str(calibration_id), "readings_added": inserted},
                )
                vouchers.suspend_fleet(conn, fleet_id, seq)
            audit.record(
                conn, actor_id, "calibration.readings_booked", calibration_id,
                {"readings_added": inserted, "fleets_suspended": affected},
            )
        suspended_now = [row["fleet_id"] for row in vouchers.list_fleets(conn) if row["suspended"]]
        count = vouchers.reading_count(conn, calibration_id)
    return {
        "calibration_id": calibration_id,
        "readings_added": inserted,
        "idempotent_replay": inserted == 0,
        "fleets_suspended": suspended_now,
        "total_readings": count["n"],
        "total_shifts": count["shifts"],
    }


def load_completed_tickets(data, actor_id):
    rows = [row.model_dump() for row in data.tickets]
    keys = {row["ticket_key"] for row in rows}
    if len(keys) != len(rows):
        raise Problem(422, "duplicate_ticket_key", "Ticket keys must be unique within the batch.")
    with pool.connection() as conn:
        inserted = vouchers.add_completed_tickets(conn, rows)
        audit.record(conn, actor_id, "tickets.completed_loaded", "completed-tickets", {"inserted": inserted})
    return {"inserted": inserted}


def load_post_repair_tickets(calibration_id, data, actor_id):
    rows = [row.model_dump() for row in data.tickets]
    keys = {row["ticket_key"] for row in rows}
    if len(keys) != len(rows):
        raise Problem(422, "duplicate_ticket_key", "Ticket keys must be unique within the batch.")
    with pool.connection() as conn:
        _calibration_or_404(conn, calibration_id)
        inserted = vouchers.add_post_repair_tickets(conn, calibration_id, rows)
        for fleet_id in sorted({row["fleet_id"] for row in rows}):
            vouchers.upsert_fleet(conn, fleet_id)
        audit.record(conn, actor_id, "tickets.post_repair_loaded", calibration_id, {"inserted": inserted})
    return {"calibration_id": calibration_id, "inserted": inserted}


def _folds(conn, calibration_id):
    pairs = vouchers.readings(conn, calibration_id)
    records = [
        {"id": row["record_key"], "shift_id": row["shift_id"],
         "old_reading": float(row["old_reading"]), "new_reading": float(row["new_reading"])}
        for row in pairs
    ]
    try:
        return calibration.holdout_folds(records)
    except ValueError as error:
        raise Problem(422, "calibration_unusable", str(error)) from None


def run_recompute(calibration_id, actor_id):
    with pool.connection() as conn:
        _calibration_or_404(conn, calibration_id, lock=True)
        old_rows = vouchers.completed_ticket_rows(conn)
        post_rows = vouchers.post_repair_ticket_rows(conn, calibration_id)
        if not old_rows:
            raise Problem(422, "reference_tickets_missing", "Book old-gauge completed tickets before recomputing.")
        if not post_rows:
            raise Problem(422, "post_repair_tickets_missing", "Book post-repair tickets before recomputing.")
        folds = _folds(conn, calibration_id)
        old_tickets = [
            {**row, "lateral_mm": float(row["lateral_mm"]), "radial_mm": float(row["radial_mm"]),
             "tension_cv_pct": float(row["tension_cv_pct"]), "deep_rim": int(row["deep_rim"]),
             "actual_minutes": float(row["actual_minutes"])}
            for row in old_rows
        ]
        post_tickets = [
            {**row, "lateral_mm_new": float(row["lateral_mm_new"]), "radial_mm": float(row["radial_mm"]),
             "tension_cv_pct": float(row["tension_cv_pct"]), "deep_rim": int(row["deep_rim"]),
             "actual_minutes": float(row["actual_minutes"])}
            for row in post_rows
        ]
        try:
            result = recompute.recompute(folds, old_tickets, post_tickets)
        except ValueError as error:
            raise Problem(422, "recompute_input_invalid", str(error)) from None

        previous = vouchers.latest_cycle(conn, calibration_id, lock=True)
        if previous is not None:
            vouchers.supersede_cycles(conn, calibration_id)
        cycle_no = (previous["cycle_no"] + 1) if previous else 1
        cycle = vouchers.insert_cycle(conn, calibration_id, cycle_no, result, actor_id)

        for fleet_id, entitlement in result["entitlements_minutes"].items():
            vouchers.upsert_fleet(conn, fleet_id)
            current = vouchers.lock_fleet(conn, fleet_id)
            state = FleetLedger(
                fleet_id=fleet_id,
                suspended=current["suspended"],
                suspend_seq=current["suspend_seq"],
                entitled_total=current["entitled_total"],
                issued_total=current["issued_total"],
                claimed_total=current["claimed_total"],
            )
            grant = ledger_domain.apply_cycle(
                state, cycle_seq=1, cycle_id=str(cycle["id"]),
                entitlement=int(entitlement),
                basis={"cycle_id": str(cycle["id"]), "fold_count": len(folds)},
            )
            vouchers.apply_fleet_cycle(
                conn, fleet_id, cycle["id"], state.entitled_total, state.issued_total,
            )
            vouchers.journal_insert(
                conn, "recompute.completed", fleet_id, actor_id,
                {"cycle_id": str(cycle["id"]), "entitlement": entitlement,
                 "granted_minutes": grant["granted_minutes"], "offset_minutes": grant["offset_minutes"]},
            )
        audit.record(conn, actor_id, "voucher.recomputed", cycle["id"],
                     {"cycle_no": cycle_no, "fleets": len(result["entitlements_minutes"])})
    return {
        "cycle_id": cycle["id"],
        "calibration_id": calibration_id,
        "cycle_no": cycle_no,
        "status": "open",
        "fold_count": len(folds),
        "entitlements_minutes": result["entitlements_minutes"],
        "created_at": cycle["created_at"],
    }


def claim_voucher(fleet_id, request_key, actor_id):
    with pool.connection() as conn:
        # Lock the fleet row first so concurrent claims serialize and the
        # idempotency check plus the balance update happen atomically.
        fleet = vouchers.lock_fleet(conn, fleet_id)
        if fleet is None:
            raise Problem(404, "fleet_missing", "This fleet has no voucher ledger yet.")
        existing = vouchers.get_claim(conn, fleet_id, request_key)
        if existing is not None:
            # Retries never reissue: return the voucher and its original basis.
            return {
                "request_key": existing["request_key"], "fleet_id": existing["fleet_id"],
                "minutes": existing["minutes"], "cycle_id": existing["cycle_id"],
                "journal_seq": existing["journal_seq"], "retried": True,
                "basis": existing["basis"], "created_at": existing["created_at"],
            }
        state = FleetLedger(
            fleet_id=fleet_id, suspended=fleet["suspended"], suspend_seq=fleet["suspend_seq"],
            entitled_total=fleet["entitled_total"], issued_total=fleet["issued_total"],
            claimed_total=fleet["claimed_total"],
        )
        try:
            record = ledger_domain.claim(
                state, journal_seq=0, request_key=request_key, claims={},
                basis_lookup=lambda ledger_: {
                    "cycle_id": str(fleet["latest_cycle_id"]) if fleet["latest_cycle_id"] else None,
                    "entitled_total": fleet["entitled_total"],
                    "issued_total": fleet["issued_total"],
                    "claimed_total_before": fleet["claimed_total"],
                },
            )
        except Suspended:
            raise Problem(423, "voucher_suspended",
                          "Claiming is paused until the latest recompute completes.") from None
        except NothingClaimable:
            raise Problem(409, "nothing_claimable", "No voucher minutes are currently available.") from None
        seq = vouchers.journal_insert(
            conn, "voucher.claimed", fleet_id, actor_id,
            {"request_key": request_key, "minutes": record["minutes"]},
        )
        saved = vouchers.insert_claim(
            conn, request_key, fleet_id, fleet["latest_cycle_id"],
            record["minutes"], record["basis"], seq, actor_id,
        )
        vouchers.advance_claimed(conn, fleet_id, record["minutes"])
        audit.record(conn, actor_id, "voucher.claimed", fleet_id,
                     {"request_key": request_key, "minutes": record["minutes"], "journal_seq": seq})
    return {
        "request_key": saved["request_key"], "fleet_id": saved["fleet_id"],
        "minutes": saved["minutes"], "cycle_id": saved["cycle_id"],
        "journal_seq": saved["journal_seq"], "retried": False,
        "basis": saved["basis"], "created_at": saved["created_at"],
    }


def fleet_status():
    with pool.connection() as conn:
        rows = vouchers.list_fleets(conn)
    return [
        {
            "fleet_id": row["fleet_id"], "suspended": row["suspended"],
            "suspend_seq": row["suspend_seq"], "latest_cycle_id": row["latest_cycle_id"],
            "entitled_total": row["entitled_total"], "issued_total": row["issued_total"],
            "claimed_total": row["claimed_total"],
            "overissued_total": max(0, row["claimed_total"] - row["entitled_total"]),
            "claimable_total": max(0, row["issued_total"] - row["claimed_total"]),
        }
        for row in rows
    ]


def calibration_detail(calibration_id):
    with pool.connection() as conn:
        record = _calibration_or_404(conn, calibration_id)
        count = vouchers.reading_count(conn, calibration_id)
    return {
        "id": record["id"], "gauge_code": record["gauge_code"],
        "installed_at": record["installed_at"], "status": record["status"],
        "reading_count": count["n"], "shift_count": count["shifts"],
        "created_at": record["created_at"],
    }

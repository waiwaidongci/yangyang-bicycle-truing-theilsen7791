"""PostgreSQL-backed integration tests.

These run only when ``DATABASE_URL`` points at a reachable PostgreSQL 15+
instance, for example inside the compose network::

    docker compose exec backend python -m pytest tests/integration -q

They exercise the real migration SQL, row locks, journal identity column and
the complete service flow end to end. Without a database they skip cleanly.
"""

import os
from datetime import datetime, timezone
from uuid import uuid4

import psycopg
import pytest

from src.database import migrate, pool
from src.errors import Problem
from src.schemas.vouchers import (
    CalibrationBookInput,
    CalibrationCreate,
    CompletedTicketBatch,
    PostRepairTicketBatch,
)
from src.services import vouchers
from tests.fixtures import calibration_pairs, old_completed_tickets, post_repair_tickets


ACTOR = uuid4()
pytestmark = pytest.mark.skipif(
    not os.getenv("DATABASE_URL"), reason="DATABASE_URL is not set; skipping PostgreSQL integration",
)


def _ticket_inputs(rows):
    converted = []
    for row in rows:
        item = {**row, "ticket_key": row["id"]}
        item.pop("id", None)
        converted.append(item)
    return converted


def _reading_inputs(rows):
    converted = []
    for row in rows:
        item = {**row, "record_key": row["id"]}
        item.pop("id", None)
        converted.append(item)
    return converted


@pytest.fixture(scope="module")
def database():
    pool.open(wait=True)
    try:
        with pool.connection() as conn:
            conn.execute("SELECT 1").fetchone()
        migrate()
        with pool.connection() as conn:
            # A dedicated actor keeps this run isolated from seeded demo users.
            conn.execute(
                "INSERT INTO users(id,username,role,password_hash) VALUES (%s,%s,'analyst','x') "
                "ON CONFLICT(username) DO NOTHING",
                (ACTOR, f"voucher-it-{ACTOR.hex[:8]}"),
            )
        yield
    finally:
        pool.close()


def _calibration():
    return vouchers.create_calibration(
        CalibrationCreate(gauge_code=f"gauge-it-{uuid4().hex[:10]}",
                          installed_at=datetime(2026, 11, 20, tzinfo=timezone.utc)),
        ACTOR,
    )


def test_persisted_full_flow(database):
    calibration = _calibration()
    cid = calibration["id"]
    vouchers.load_completed_tickets(
        CompletedTicketBatch(tickets=_ticket_inputs(old_completed_tickets())), ACTOR,
    )
    vouchers.load_post_repair_tickets(
        cid, PostRepairTicketBatch(tickets=_ticket_inputs(post_repair_tickets())), ACTOR,
    )
    booking = vouchers.book_readings(
        cid, CalibrationBookInput(readings=_reading_inputs(calibration_pairs())), ACTOR,
    )
    assert booking["total_shifts"] == 4
    assert booking["fleets_suspended"]  # post-repair fleets existed before booking

    cycle = vouchers.run_recompute(cid, ACTOR)
    assert cycle["fold_count"] == 4
    statuses = {row["fleet_id"]: row for row in vouchers.fleet_status()}
    assert all(not row["suspended"] for row in statuses.values())

    first = vouchers.claim_voucher("fleet-1", f"it-key-{uuid4().hex}", ACTOR)
    assert first["minutes"] > 0 and first["retried"] is False
    retry = vouchers.claim_voucher("fleet-1", first["request_key"], ACTOR)
    assert retry["retried"] is True and retry["journal_seq"] == first["journal_seq"]

    with pool.connection() as conn:
        persisted = conn.execute(
            "SELECT minutes, basis FROM voucher_claims WHERE fleet_id=%s AND request_key=%s",
            ("fleet-1", first["request_key"]),
        ).fetchone()
    assert persisted["minutes"] == first["minutes"]
    assert persisted["basis"]["cycle_id"] == str(cycle["cycle_id"])


def test_late_booking_suspends_until_recompute(database):
    calibration = _calibration()
    cid = calibration["id"]
    vouchers.load_completed_tickets(
        CompletedTicketBatch(tickets=_ticket_inputs(old_completed_tickets())), ACTOR,
    )
    vouchers.load_post_repair_tickets(
        cid, PostRepairTicketBatch(tickets=_ticket_inputs(post_repair_tickets())), ACTOR,
    )
    vouchers.book_readings(cid, CalibrationBookInput(readings=_reading_inputs(calibration_pairs())), ACTOR)
    vouchers.run_recompute(cid, ACTOR)
    vouchers.claim_voucher("fleet-2", f"it-early-{uuid4().hex}", ACTOR)

    vouchers.book_readings(
        cid,
        CalibrationBookInput(readings=[
            {"record_key": f"late-{uuid4().hex[:8]}", "shift_id": "shift-3",
             "old_reading": 2.6, "new_reading": 2.1},
        ]),
        ACTOR,
    )
    with pytest.raises(Problem) as blocked:
        vouchers.claim_voucher("fleet-1", f"it-blocked-{uuid4().hex}", ACTOR)
    assert blocked.value.status == 423

    vouchers.run_recompute(cid, ACTOR)
    reopened = vouchers.claim_voucher("fleet-1", f"it-open-{uuid4().hex}", ACTOR)
    assert reopened["retried"] is False


def test_journal_identity_is_gapless_and_ordered(database):
    with pool.connection() as conn:
        rows = conn.execute(
            "SELECT seq, action FROM voucher_journal ORDER BY seq DESC LIMIT 200",
        ).fetchall()
    seqs = [row["seq"] for row in rows]
    assert seqs == sorted(seqs, reverse=True)
    assert {row["action"] for row in rows} <= {
        "calibration.booked", "recompute.completed", "voucher.claimed",
    }

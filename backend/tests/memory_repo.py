"""In-memory stand-in for models.vouchers plus a fake connection pool.

The service module only relies on the function signatures in
``src.models.vouchers`` and the ``pool.connection()`` context manager. This
harness reproduces them in process state (including FOR UPDATE row locking
and journal ordering) so the full service orchestration can be tested
without PostgreSQL.
"""

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import src.services.vouchers as voucher_service
from src.models import vouchers as voucher_model


def now():
    return datetime.now(timezone.utc)


@dataclass
class MemoryStore:
    calibrations: dict = field(default_factory=dict)
    readings: dict = field(default_factory=dict)          # calibration_id -> list
    completed: dict = field(default_factory=dict)         # ticket_key -> row
    post_repair: dict = field(default_factory=dict)       # ticket_key -> row
    cycles: dict = field(default_factory=dict)            # id -> row
    fleets: dict = field(default_factory=dict)            # fleet_id -> row
    claims: dict = field(default_factory=dict)             # request_key -> row
    journal: list = field(default_factory=list)
    locked: set = field(default_factory=set)
    audit: list = field(default_factory=list)


class FakeConn:
    def __init__(self, store):
        self.store = store

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        # Locks release at transaction end.
        self.store.locked.clear()
        return False


class FakePool:
    def __init__(self, store):
        self.store = store

    @contextmanager
    def connection(self):
        conn = FakeConn(self.store)
        with conn:
            yield conn


class InMemoryVouchers:
    def __init__(self, store: MemoryStore):
        self.store = store

    def create_calibration(self, conn, gauge_code, installed_at, actor_id):
        record = {
            "id": uuid4(), "gauge_code": gauge_code, "installed_at": installed_at,
            "status": "open", "created_by": actor_id, "created_at": now(),
        }
        self.store.calibrations[gauge_code] = record
        return record

    def get_calibration(self, conn, calibration_id, lock=False):
        for record in self.store.calibrations.values():
            if str(record["id"]) == str(calibration_id):
                if lock:
                    self.store.locked.add(("cal", record["id"]))
                return record
        return None

    def get_calibration_by_code(self, conn, gauge_code):
        return self.store.calibrations.get(gauge_code)

    def add_readings(self, conn, calibration_id, rows, actor_id):
        bucket = self.store.readings.setdefault(calibration_id, [])
        existing = {row["record_key"] for row in bucket}
        inserted = 0
        for row in rows:
            if row["record_key"] in existing:
                continue
            bucket.append({"id": uuid4(), "calibration_id": calibration_id, **row,
                           "booked_by": actor_id, "booked_at": now()})
            existing.add(row["record_key"])
            inserted += 1
        return inserted

    def readings(self, conn, calibration_id):
        return [
            {"record_key": row["record_key"], "shift_id": row["shift_id"],
             "old_reading": row["old_reading"], "new_reading": row["new_reading"]}
            for row in self.store.readings.get(calibration_id, [])
        ]

    def reading_count(self, conn, calibration_id):
        rows = self.store.readings.get(calibration_id, [])
        return {"n": len(rows), "shifts": len({row["shift_id"] for row in rows})}

    def affected_fleets(self, conn, calibration_id):
        return sorted({
            row["fleet_id"] for row in self.store.post_repair.values()
            if str(row["calibration_id"]) == str(calibration_id)
        })

    def add_completed_tickets(self, conn, rows):
        inserted = 0
        for row in rows:
            if row["ticket_key"] in self.store.completed:
                continue
            self.store.completed[row["ticket_key"]] = {"id": uuid4(), **row, "created_at": now()}
            inserted += 1
        return inserted

    def add_post_repair_tickets(self, conn, calibration_id, rows):
        inserted = 0
        for row in rows:
            if row["ticket_key"] in self.store.post_repair:
                continue
            self.store.post_repair[row["ticket_key"]] = {
                "id": uuid4(), "calibration_id": calibration_id, **row, "created_at": now(),
            }
            inserted += 1
        return inserted

    def completed_ticket_rows(self, conn):
        return sorted((
            {"id": row["ticket_key"], "fleet_id": row["fleet_id"], "shift_id": row["shift_id"],
             "lateral_mm": row["lateral_mm"], "radial_mm": row["radial_mm"],
             "tension_cv_pct": row["tension_cv_pct"], "deep_rim": row["deep_rim"],
             "actual_minutes": row["actual_minutes"]}
            for row in self.store.completed.values()
        ), key=lambda row: row["id"])

    def post_repair_ticket_rows(self, conn, calibration_id):
        return sorted((
            {"id": row["ticket_key"], "fleet_id": row["fleet_id"], "shift_id": row["shift_id"],
             "lateral_mm_new": row["lateral_mm_new"], "radial_mm": row["radial_mm"],
             "tension_cv_pct": row["tension_cv_pct"], "deep_rim": row["deep_rim"],
             "actual_minutes": row["actual_minutes"]}
            for row in self.store.post_repair.values()
            if str(row["calibration_id"]) == str(calibration_id)
        ), key=lambda row: row["id"])

    def upsert_fleet(self, conn, fleet_id):
        row = self.store.fleets.get(fleet_id)
        if row is None:
            row = {
                "fleet_id": fleet_id, "suspended": False, "suspend_seq": None,
                "latest_cycle_id": None, "entitled_total": 0, "issued_total": 0,
                "claimed_total": 0, "updated_at": now(),
            }
            self.store.fleets[fleet_id] = row
        return row

    def lock_fleet(self, conn, fleet_id):
        row = self.store.fleets.get(fleet_id)
        if row is not None:
            if fleet_id in self.store.locked:
                raise RuntimeError("row already locked")
            self.store.locked.add(fleet_id)
        return row

    def suspend_fleet(self, conn, fleet_id, suspend_seq):
        row = self.store.fleets[fleet_id]
        row["suspended"] = True
        row["suspend_seq"] = suspend_seq
        row["updated_at"] = now()

    def list_fleets(self, conn):
        return [dict(row) for _, row in sorted(self.store.fleets.items())]

    def journal_insert(self, conn, action, fleet_id, actor_id, details):
        seq = len(self.store.journal) + 1
        self.store.journal.append(
            {"seq": seq, "action": action, "fleet_id": fleet_id,
             "actor_id": actor_id, "details": details, "created_at": now()},
        )
        return seq

    def latest_cycle(self, conn, calibration_id, lock=False):
        rows = [row for row in self.store.cycles.values()
                if str(row["calibration_id"]) == str(calibration_id)]
        if not rows:
            return None
        row = max(rows, key=lambda item: item["cycle_no"])
        if lock:
            self.store.locked.add(("cycle", row["id"]))
        return row

    def supersede_cycles(self, conn, calibration_id):
        for row in self.store.cycles.values():
            if str(row["calibration_id"]) == str(calibration_id):
                row["status"] = "superseded"

    def insert_cycle(self, conn, calibration_id, cycle_no, report, actor_id):
        row = {
            "id": uuid4(), "calibration_id": calibration_id, "cycle_no": cycle_no,
            "status": "open", "fold_count": len(report["folds"]), "report": report,
            "created_by": actor_id, "created_at": now(),
        }
        self.store.cycles[row["id"]] = row
        return row

    def apply_fleet_cycle(self, conn, fleet_id, cycle_id, entitled_total, issued_total):
        row = self.store.fleets[fleet_id]
        row["latest_cycle_id"] = cycle_id
        row["entitled_total"] = entitled_total
        row["issued_total"] = issued_total
        row["suspended"] = False
        row["suspend_seq"] = None
        row["updated_at"] = now()

    def get_claim(self, conn, fleet_id, request_key, lock=False):
        return self.store.claims.get((fleet_id, request_key))

    def insert_claim(self, conn, request_key, fleet_id, cycle_id, minutes, basis, journal_seq, actor_id):
        row = {
            "request_key": request_key, "fleet_id": fleet_id, "cycle_id": cycle_id,
            "minutes": minutes, "basis": basis, "journal_seq": journal_seq,
            "claimed_by": actor_id, "created_at": now(),
        }
        self.store.claims[(fleet_id, request_key)] = row
        return row

    def advance_claimed(self, conn, fleet_id, minutes):
        self.store.fleets[fleet_id]["claimed_total"] += minutes
        self.store.fleets[fleet_id]["updated_at"] = now()


def install(monkeypatch):
    """Point the service at the in-memory repository and pool."""
    store = MemoryStore()
    fake = InMemoryVouchers(store)
    monkeypatch.setattr(voucher_service.vouchers, "create_calibration", fake.create_calibration)
    monkeypatch.setattr(voucher_service.vouchers, "get_calibration", fake.get_calibration)
    monkeypatch.setattr(voucher_service.vouchers, "get_calibration_by_code", fake.get_calibration_by_code)
    monkeypatch.setattr(voucher_service.vouchers, "add_readings", fake.add_readings)
    monkeypatch.setattr(voucher_service.vouchers, "readings", fake.readings)
    monkeypatch.setattr(voucher_service.vouchers, "reading_count", fake.reading_count)
    monkeypatch.setattr(voucher_service.vouchers, "affected_fleets", fake.affected_fleets)
    monkeypatch.setattr(voucher_service.vouchers, "add_completed_tickets", fake.add_completed_tickets)
    monkeypatch.setattr(voucher_service.vouchers, "add_post_repair_tickets", fake.add_post_repair_tickets)
    monkeypatch.setattr(voucher_service.vouchers, "completed_ticket_rows", fake.completed_ticket_rows)
    monkeypatch.setattr(voucher_service.vouchers, "post_repair_ticket_rows", fake.post_repair_ticket_rows)
    monkeypatch.setattr(voucher_service.vouchers, "upsert_fleet", fake.upsert_fleet)
    monkeypatch.setattr(voucher_service.vouchers, "lock_fleet", fake.lock_fleet)
    monkeypatch.setattr(voucher_service.vouchers, "suspend_fleet", fake.suspend_fleet)
    monkeypatch.setattr(voucher_service.vouchers, "list_fleets", fake.list_fleets)
    monkeypatch.setattr(voucher_service.vouchers, "journal_insert", fake.journal_insert)
    monkeypatch.setattr(voucher_service.vouchers, "latest_cycle", fake.latest_cycle)
    monkeypatch.setattr(voucher_service.vouchers, "supersede_cycles", fake.supersede_cycles)
    monkeypatch.setattr(voucher_service.vouchers, "insert_cycle", fake.insert_cycle)
    monkeypatch.setattr(voucher_service.vouchers, "apply_fleet_cycle", fake.apply_fleet_cycle)
    monkeypatch.setattr(voucher_service.vouchers, "get_claim", fake.get_claim)
    monkeypatch.setattr(voucher_service.vouchers, "insert_claim", fake.insert_claim)
    monkeypatch.setattr(voucher_service.vouchers, "advance_claimed", fake.advance_claimed)
    monkeypatch.setattr(voucher_service.pool, "connection", FakePool(store).connection)
    monkeypatch.setattr(voucher_service.audit, "record",
                        lambda conn, actor, action, resource, details: store.audit.append(
                            {"action": action, "resource": str(resource), "details": details}))
    return store

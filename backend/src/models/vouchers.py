"""SQL access for gauge calibrations, recompute cycles and voucher claims."""

from uuid import uuid4

from psycopg.types.json import Jsonb


def create_calibration(conn, gauge_code, installed_at, actor_id):
    return conn.execute(
        """INSERT INTO gauge_calibrations(id,gauge_code,installed_at,created_by)
        VALUES (%s,%s,%s,%s)
        ON CONFLICT(gauge_code) DO NOTHING RETURNING *""",
        (uuid4(), gauge_code, installed_at, actor_id),
    ).fetchone()


def get_calibration(conn, calibration_id, lock=False):
    clause = "FOR UPDATE" if lock else ""
    return conn.execute(
        f"SELECT * FROM gauge_calibrations WHERE id=%s {clause}", (calibration_id,),
    ).fetchone()


def get_calibration_by_code(conn, gauge_code):
    return conn.execute("SELECT * FROM gauge_calibrations WHERE gauge_code=%s", (gauge_code,)).fetchone()


def add_readings(conn, calibration_id, rows, actor_id):
    inserted = 0
    for row in rows:
        saved = conn.execute(
            """INSERT INTO calibration_readings(id,calibration_id,record_key,shift_id,old_reading,new_reading,booked_by)
            VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(calibration_id,record_key) DO NOTHING RETURNING id""",
            (uuid4(), calibration_id, row["record_key"], row["shift_id"],
             row["old_reading"], row["new_reading"], actor_id),
        ).fetchone()
        if saved:
            inserted += 1
    return inserted


def readings(conn, calibration_id):
    return conn.execute(
        "SELECT record_key, shift_id, old_reading, new_reading FROM calibration_readings "
        "WHERE calibration_id=%s ORDER BY booked_at, record_key",
        (calibration_id,),
    ).fetchall()


def reading_count(conn, calibration_id):
    return conn.execute(
        "SELECT count(*) AS n, count(DISTINCT shift_id) AS shifts "
        "FROM calibration_readings WHERE calibration_id=%s",
        (calibration_id,),
    ).fetchone()


def affected_fleets(conn, calibration_id):
    return [
        row["fleet_id"] for row in conn.execute(
            "SELECT DISTINCT fleet_id FROM post_repair_tickets "
            "WHERE calibration_id=%s ORDER BY fleet_id",
            (calibration_id,),
        ).fetchall()
    ]


def add_completed_tickets(conn, rows):
    inserted = 0
    for row in rows:
        saved = conn.execute(
            """INSERT INTO completed_tickets(id,ticket_key,fleet_id,shift_id,lateral_mm,radial_mm,
            tension_cv_pct,deep_rim,actual_minutes)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(ticket_key) DO NOTHING RETURNING id""",
            (uuid4(), row["ticket_key"], row["fleet_id"], row["shift_id"], row["lateral_mm"],
             row["radial_mm"], row["tension_cv_pct"], row["deep_rim"], row["actual_minutes"]),
        ).fetchone()
        if saved:
            inserted += 1
    return inserted


def add_post_repair_tickets(conn, calibration_id, rows):
    inserted = 0
    for row in rows:
        saved = conn.execute(
            """INSERT INTO post_repair_tickets(id,ticket_key,fleet_id,shift_id,calibration_id,
            lateral_mm_new,radial_mm,tension_cv_pct,deep_rim,actual_minutes)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(ticket_key) DO NOTHING RETURNING id""",
            (uuid4(), row["ticket_key"], row["fleet_id"], row["shift_id"], calibration_id,
             row["lateral_mm_new"], row["radial_mm"], row["tension_cv_pct"], row["deep_rim"],
             row["actual_minutes"]),
        ).fetchone()
        if saved:
            inserted += 1
    return inserted


def completed_ticket_rows(conn):
    return conn.execute(
        """SELECT ticket_key AS id, fleet_id, shift_id, lateral_mm, radial_mm,
        tension_cv_pct, deep_rim, actual_minutes FROM completed_tickets ORDER BY ticket_key""",
    ).fetchall()


def post_repair_ticket_rows(conn, calibration_id):
    return conn.execute(
        """SELECT ticket_key AS id, fleet_id, shift_id, lateral_mm_new, radial_mm,
        tension_cv_pct, deep_rim, actual_minutes FROM post_repair_tickets
        WHERE calibration_id=%s ORDER BY ticket_key""",
        (calibration_id,),
    ).fetchall()


def upsert_fleet(conn, fleet_id):
    return conn.execute(
        """INSERT INTO voucher_fleets(fleet_id) VALUES (%s)
        ON CONFLICT(fleet_id) DO UPDATE SET fleet_id=EXCLUDED.fleet_id RETURNING *""",
        (fleet_id,),
    ).fetchone()


def lock_fleet(conn, fleet_id):
    return conn.execute("SELECT * FROM voucher_fleets WHERE fleet_id=%s FOR UPDATE", (fleet_id,)).fetchone()


def suspend_fleet(conn, fleet_id, suspend_seq):
    conn.execute(
        "UPDATE voucher_fleets SET suspended=true, suspend_seq=%s, updated_at=now() WHERE fleet_id=%s",
        (suspend_seq, fleet_id),
    )


def list_fleets(conn):
    return conn.execute("SELECT * FROM voucher_fleets ORDER BY fleet_id").fetchall()


def journal_insert(conn, action, fleet_id, actor_id, details):
    row = conn.execute(
        "INSERT INTO voucher_journal(action,fleet_id,actor_id,details) VALUES (%s,%s,%s,%s) RETURNING seq",
        (action, fleet_id, actor_id, Jsonb(details)),
    ).fetchone()
    return row["seq"]


def latest_cycle(conn, calibration_id, lock=False):
    clause = "FOR UPDATE" if lock else ""
    return conn.execute(
        f"""SELECT * FROM voucher_cycles WHERE calibration_id=%s
        ORDER BY cycle_no DESC LIMIT 1 {clause}""",
        (calibration_id,),
    ).fetchone()


def supersede_cycles(conn, calibration_id):
    conn.execute("UPDATE voucher_cycles SET status='superseded' WHERE calibration_id=%s", (calibration_id,))


def insert_cycle(conn, calibration_id, cycle_no, report, actor_id):
    return conn.execute(
        """INSERT INTO voucher_cycles(id,calibration_id,cycle_no,status,fold_count,report,created_by)
        VALUES (%s,%s,%s,'open',%s,%s,%s) RETURNING *""",
        (uuid4(), calibration_id, cycle_no, len(report["folds"]), Jsonb(report), actor_id),
    ).fetchone()


def apply_fleet_cycle(conn, fleet_id, cycle_id, entitled_total, issued_total):
    conn.execute(
        """UPDATE voucher_fleets SET latest_cycle_id=%s, entitled_total=%s, issued_total=%s,
        suspended=false, suspend_seq=NULL, updated_at=now() WHERE fleet_id=%s""",
        (cycle_id, entitled_total, issued_total, fleet_id),
    )


def get_claim(conn, fleet_id, request_key, lock=False):
    clause = "FOR UPDATE" if lock else ""
    return conn.execute(
        f"SELECT * FROM voucher_claims WHERE fleet_id=%s AND request_key=%s {clause}",
        (fleet_id, request_key),
    ).fetchone()


def insert_claim(conn, request_key, fleet_id, cycle_id, minutes, basis, journal_seq, actor_id):
    return conn.execute(
        """INSERT INTO voucher_claims(request_key,fleet_id,cycle_id,minutes,basis,journal_seq,claimed_by)
        VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
        (request_key, fleet_id, cycle_id, minutes, Jsonb(basis), journal_seq, actor_id),
    ).fetchone()


def advance_claimed(conn, fleet_id, minutes):
    conn.execute(
        "UPDATE voucher_fleets SET claimed_total=claimed_total+%s, updated_at=now() WHERE fleet_id=%s",
        (minutes, fleet_id),
    )

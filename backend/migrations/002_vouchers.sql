-- Gauge replacement calibration and make-up-time voucher ledger.

-- A gauge replacement event defines one calibration era.
CREATE TABLE gauge_calibrations (
    id uuid PRIMARY KEY,
    gauge_code text NOT NULL UNIQUE,
    installed_at timestamptz NOT NULL,
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','superseded')),
    created_by uuid REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now()
);

-- Same-wheel paired readings, each attributed to a shift for leave-one-shift-out.
CREATE TABLE calibration_readings (
    id uuid PRIMARY KEY,
    calibration_id uuid NOT NULL REFERENCES gauge_calibrations(id),
    record_key text NOT NULL,
    shift_id text NOT NULL,
    old_reading numeric(9,4) NOT NULL CHECK (old_reading BETWEEN 0 AND 12),
    new_reading numeric(9,4) NOT NULL CHECK (new_reading BETWEEN 0 AND 12),
    booked_by uuid REFERENCES users(id),
    booked_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (calibration_id, record_key)
);
CREATE INDEX calibration_readings_shift ON calibration_readings (calibration_id, shift_id);

-- Completed tickets on the original gauge; the reference data for the original model.
CREATE TABLE completed_tickets (
    id uuid PRIMARY KEY,
    ticket_key text NOT NULL UNIQUE,
    fleet_id text NOT NULL,
    shift_id text NOT NULL,
    lateral_mm numeric(9,4) NOT NULL CHECK (lateral_mm BETWEEN 0 AND 12),
    radial_mm numeric(9,4) NOT NULL CHECK (radial_mm BETWEEN 0 AND 12),
    tension_cv_pct numeric(9,4) NOT NULL CHECK (tension_cv_pct BETWEEN 0 AND 100),
    deep_rim smallint NOT NULL CHECK (deep_rim IN (0,1)),
    actual_minutes numeric(9,4) NOT NULL CHECK (actual_minutes BETWEEN 0 AND 180),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX completed_tickets_fleet ON completed_tickets (fleet_id);

-- Tickets completed after the gauge replacement; readings are on the new gauge.
CREATE TABLE post_repair_tickets (
    id uuid PRIMARY KEY,
    ticket_key text NOT NULL UNIQUE,
    fleet_id text NOT NULL,
    shift_id text NOT NULL,
    calibration_id uuid NOT NULL REFERENCES gauge_calibrations(id),
    lateral_mm_new numeric(9,4) NOT NULL CHECK (lateral_mm_new BETWEEN 0 AND 12),
    radial_mm numeric(9,4) NOT NULL CHECK (radial_mm BETWEEN 0 AND 12),
    tension_cv_pct numeric(9,4) NOT NULL CHECK (tension_cv_pct BETWEEN 0 AND 100),
    deep_rim smallint NOT NULL CHECK (deep_rim IN (0,1)),
    actual_minutes numeric(9,4) NOT NULL CHECK (actual_minutes BETWEEN 0 AND 180),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX post_repair_tickets_fleet ON post_repair_tickets (fleet_id);
CREATE INDEX post_repair_tickets_calibration ON post_repair_tickets (calibration_id);

-- One authoritative recompute cycle per calibration; only the latest is open.
CREATE TABLE voucher_cycles (
    id uuid PRIMARY KEY,
    calibration_id uuid NOT NULL REFERENCES gauge_calibrations(id),
    cycle_no integer NOT NULL,
    status text NOT NULL CHECK (status IN ('open','superseded')),
    fold_count integer NOT NULL CHECK (fold_count >= 2),
    report jsonb NOT NULL,
    created_by uuid REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (calibration_id, cycle_no)
);
CREATE INDEX voucher_cycles_latest ON voucher_cycles (calibration_id, created_at DESC);

-- Per-fleet running voucher position. Row locks serialize booking against claims.
CREATE TABLE voucher_fleets (
    fleet_id text PRIMARY KEY,
    suspended boolean NOT NULL DEFAULT false,
    suspend_seq bigint,
    latest_cycle_id uuid REFERENCES voucher_cycles(id),
    entitled_total integer NOT NULL DEFAULT 0 CHECK (entitled_total >= 0),
    issued_total integer NOT NULL DEFAULT 0 CHECK (issued_total >= 0),
    claimed_total integer NOT NULL DEFAULT 0 CHECK (claimed_total >= 0),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK (claimed_total <= issued_total),
    CHECK ((suspended) = (suspend_seq IS NOT NULL))
);

-- Append-only ordering device. Booking and claiming interleave by insertion order.
CREATE TABLE voucher_journal (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    action text NOT NULL CHECK (action IN ('calibration.booked','recompute.completed','voucher.claimed')),
    fleet_id text,
    actor_id uuid REFERENCES users(id),
    details jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX voucher_journal_fleet_seq ON voucher_journal (fleet_id, seq);

-- Idempotent claim records. A request key returns the exact original voucher.
-- Idempotency is scoped per fleet: the same key used by two different fleets
-- represents two distinct claims.
CREATE TABLE voucher_claims (
    request_key text NOT NULL,
    fleet_id text NOT NULL REFERENCES voucher_fleets(fleet_id),
    cycle_id uuid REFERENCES voucher_cycles(id),
    minutes integer NOT NULL CHECK (minutes > 0),
    basis jsonb NOT NULL,
    journal_seq bigint NOT NULL,
    claimed_by uuid REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (fleet_id, request_key)
);
CREATE INDEX voucher_claims_request_key ON voucher_claims (request_key);

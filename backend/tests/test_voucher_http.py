"""HTTP contract tests for the voucher routes.

Service functions are replaced with in-memory fakes so these tests focus on
routing, auth dependency wiring, idempotency header handling and request
validation rather than SQL behaviour.
"""

import pytest
from fastapi.testclient import TestClient

from src.app import app
from src.enums import Role
from src.routes import vouchers as voucher_routes
from src.security import current_user


ANALYST = {"id": "00000000-0000-0000-0000-0000000000aa", "username": "analyst", "role": Role.ANALYST}
READER = {"id": "00000000-0000-0000-0000-0000000000bb", "username": "reader", "role": Role.READER}


@pytest.fixture()
def client(monkeypatch):
    captured = {}

    def fake_create(data, actor_id):
        captured["created"] = data.model_dump()
        return {
            "id": "11111111-1111-1111-1111-111111111111",
            "gauge_code": data.gauge_code, "installed_at": data.installed_at,
            "status": "open", "reading_count": 0, "shift_count": 0,
            "created_at": "2026-11-20T00:00:00Z",
        }

    def fake_book(calibration_id, data, actor_id):
        captured["booked"] = [row.model_dump() for row in data.readings]
        return {
            "calibration_id": str(calibration_id), "readings_added": len(data.readings),
            "idempotent_replay": False, "fleets_suspended": ["fleet-1"],
            "total_readings": len(data.readings), "total_shifts": 2,
        }

    def fake_claim(fleet_id, request_key, actor_id):
        captured["claim_key"] = request_key
        return {
            "request_key": request_key, "fleet_id": fleet_id, "minutes": 37,
            "cycle_id": "22222222-2222-2222-2222-222222222222", "journal_seq": 9,
            "retried": False, "basis": {"cycle_id": "22222222-2222-2222-2222-222222222222"},
            "created_at": "2026-11-21T08:00:00Z",
        }

    def fake_status():
        return [{
            "fleet_id": "fleet-1", "suspended": True, "suspend_seq": 7,
            "latest_cycle_id": "22222222-2222-2222-2222-222222222222",
            "entitled_total": 40, "issued_total": 40, "claimed_total": 3,
            "overissued_total": 0, "claimable_total": 37,
        }]

    monkeypatch.setattr(voucher_routes.vouchers, "create_calibration", fake_create)
    monkeypatch.setattr(voucher_routes.vouchers, "book_readings", fake_book)
    monkeypatch.setattr(voucher_routes.vouchers, "claim_voucher", fake_claim)
    monkeypatch.setattr(voucher_routes.vouchers, "fleet_status", fake_status)
    app.dependency_overrides[voucher_routes.require_analyst] = lambda: ANALYST
    app.dependency_overrides[current_user] = lambda: READER
    yield TestClient(app), captured
    app.dependency_overrides.clear()


def test_create_calibration_contract(client):
    http, captured = client
    response = http.post(
        "/api/gauge-vouchers/calibrations",
        json={"gauge_code": "gauge-9", "installed_at": "2026-11-20T00:00:00Z"},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["gauge_code"] == "gauge-9"
    assert body["reading_count"] == 0 and body["shift_count"] == 0
    assert captured["created"]["gauge_code"] == "gauge-9"


def test_book_readings_contract_and_validation(client):
    http, _ = client
    valid = {
        "readings": [
            {"record_key": "p1", "shift_id": "s1", "old_reading": 2.1, "new_reading": 1.8},
            {"record_key": "p2", "shift_id": "s2", "old_reading": 3.4, "new_reading": 2.9},
        ],
    }
    response = http.post(
        "/api/gauge-vouchers/calibrations/11111111-1111-1111-1111-111111111111/readings",
        json=valid,
    )
    assert response.status_code == 200
    assert response.json()["fleets_suspended"] == ["fleet-1"]

    bad = {"readings": [{"record_key": "p1", "shift_id": "s1", "old_reading": 99, "new_reading": 1.8}]}
    rejected = http.post(
        "/api/gauge-vouchers/calibrations/11111111-1111-1111-1111-111111111111/readings",
        json=bad,
    )
    assert rejected.status_code == 422


def test_claim_requires_idempotency_header(client):
    http, captured = client
    missing = http.post("/api/gauge-vouchers/fleets/fleet-1/claims")
    assert missing.status_code == 422
    ok = http.post(
        "/api/gauge-vouchers/fleets/fleet-1/claims",
        headers={"Idempotency-Key": "claim-key-123"},
    )
    assert ok.status_code == 201
    assert ok.json()["minutes"] == 37
    assert ok.json()["basis"]["cycle_id"]
    assert captured["claim_key"] == "claim-key-123"


def test_fleet_status_is_reader_visible(client):
    http, _ = client
    response = http.get("/api/gauge-vouchers/fleets")
    assert response.status_code == 200
    fleet = response.json()[0]
    assert fleet["fleet_id"] == "fleet-1"
    assert fleet["suspended"] is True
    assert fleet["claimable_total"] == fleet["issued_total"] - fleet["claimed_total"]


def test_unauthenticated_request_is_rejected(monkeypatch):
    # No dependency overrides: the bearer dependency must reject an empty client.
    app.dependency_overrides.clear()
    response = TestClient(app).get("/api/gauge-vouchers/fleets")
    assert response.status_code == 401

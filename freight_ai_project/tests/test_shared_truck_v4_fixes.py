"""Failing tests for the 4 shared-truck v4 fixes."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.models.shared_truck import (
    Booking,
    Driver,
    SharedCustomer,
    Stop,
    Trip,
    Truck,
)
from app.services.shared_truck.operations import (
    OtpAttemptsExceededError,
    ProofVerificationError,
    complete_stop,
    transfer_booking_load,
)
from app.services.shared_truck.us_truck_capacity import kg_to_lb

engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def _override_db():
    db = TestingSession()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(autouse=True)
def _isolated_db(monkeypatch):
    monkeypatch.setattr(settings, "API_SECRET_KEY", "shared-truck-v4-key")
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    prev = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = _override_db
    yield
    if prev is not None:
        app.dependency_overrides[get_db] = prev
    else:
        app.dependency_overrides.pop(get_db, None)


client = TestClient(app, headers={"X-API-Key": "shared-truck-v4-key"})


def _utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def test_1_transfer_saves_feasible_route_order_and_renumbers_stops():
    """Transfer drop must be inserted BEFORE a later existing stop when needed for its deadline, not appended at end."""
    db = TestingSession()
    now = _utc_now()
    cust = SharedCustomer(name="Cust", phone="999")
    t1 = Truck(
        reg_no="TR-V4-BRK1", body_type="DRY_VAN", max_weight_kg=10000, max_volume_m3=40,
        cost_per_km=20, load_kg=1000, load_m3=2, current_lat=12.97, current_lng=77.59,
        last_gps_at=now, documents_valid=True, status="BREAKDOWN", lifecycle_status="UNDER_REPAIR",
    )
    t2 = Truck(
        reg_no="TR-V4-RES1", body_type="DRY_VAN", max_weight_kg=10000, max_volume_m3=40,
        cost_per_km=20, load_kg=1000, load_m3=2, current_lat=12.97, current_lng=77.59,
        last_gps_at=now, documents_valid=True, status="ON_TRIP", lifecycle_status="READY_TO_LOAD",
    )
    db.add_all([cust, t1, t2])
    db.flush()

    # Existing booking on t2 going FAR (13.6, 77.59) with plenty of deadline
    b_far = Booking(
        customer_id=cust.id, pickup_lat=12.97, pickup_lng=77.59, drop_lat=13.6, drop_lng=77.59,
        weight_kg=1000, volume_m3=2, material_type="GENERAL", price=2000,
        ready_at=now - timedelta(hours=1), deliver_by=now + timedelta(hours=6),
        status="PICKED_UP", truck_id=t2.id,
    )
    # Transferred booking on t1 going NEAR (12.98, 77.59) with tight deadline (30 min) -> MUST be inserted at seq 1!
    b_near = Booking(
        customer_id=cust.id, pickup_lat=12.97, pickup_lng=77.59, drop_lat=12.98, drop_lng=77.59,
        weight_kg=1000, volume_m3=2, material_type="GENERAL", price=2000,
        ready_at=now - timedelta(hours=1), deliver_by=now + timedelta(minutes=30),
        status="PICKED_UP", truck_id=t1.id, transfer_handover_code="112233",
    )
    db.add_all([b_far, b_near])
    db.flush()

    trip1 = Trip(truck_id=t1.id, status="ACTIVE")
    trip2 = Trip(truck_id=t2.id, status="ACTIVE")
    db.add_all([trip1, trip2])
    db.flush()

    stop_near = Stop(trip_id=trip1.id, booking_id=b_near.id, type="DROP", lat=12.98, lng=77.59, seq=1, deliver_by=now + timedelta(minutes=30), weight_kg=1000, volume_m3=2)
    stop_far = Stop(trip_id=trip2.id, booking_id=b_far.id, type="DROP", lat=13.6, lng=77.59, seq=1, deliver_by=now + timedelta(hours=6), weight_kg=1000, volume_m3=2)
    db.add_all([stop_near, stop_far])
    db.commit()

    transfer_booking_load(db, t1.id, b_near.id, t2.id, now=now)

    ordered = db.query(Stop).filter(Stop.trip_id == trip2.id).order_by(Stop.seq.asc()).all()
    assert [(s.booking_id, s.type, s.seq) for s in ordered] == [
        (b_near.id, "COLLECT", 1),
        (b_near.id, "DROP", 2),
        (b_far.id, "DROP", 3),
    ]
    db.close()


def test_2_us_truck_transfer_treats_cargo_as_onboard_during_route_check():
    db = TestingSession()
    now = _utc_now()
    cust = SharedCustomer(name="Cust", phone="999")
    t1 = Truck(
        reg_no="TR-V4-US-BRK", body_type="DRY_VAN", truck_type_code="DRY_VAN_53",
        measured_payload_lb=45000, measured_length_in=630, measured_width_in=99,
        measured_height_in=108, measured_door_width_in=98, measured_door_height_in=105,
        max_weight_kg=25000, max_volume_m3=100, cost_per_km=20, load_kg=2000, load_m3=5,
        current_lat=12.97, current_lng=77.59, last_gps_at=now,
        documents_valid=True, status="BREAKDOWN", lifecycle_status="UNDER_REPAIR",
    )
    t2 = Truck(
        reg_no="TR-V4-US-RES", body_type="DRY_VAN", truck_type_code="DRY_VAN_53",
        measured_payload_lb=45000, measured_length_in=630, measured_width_in=99,
        measured_height_in=108, measured_door_width_in=98, measured_door_height_in=105,
        max_weight_kg=25000, max_volume_m3=100, cost_per_km=20, load_kg=0, load_m3=0,
        current_lat=12.97, current_lng=77.59, last_gps_at=now,
        documents_valid=True, status="IDLE", lifecycle_status="READY_TO_LOAD",
    )
    db.add_all([cust, t1, t2])
    db.flush()
    b = Booking(
        customer_id=cust.id, pickup_lat=12.97, pickup_lng=77.59, drop_lat=12.98, drop_lng=77.62,
        weight_kg=2000, weight_lb=kg_to_lb(2000), volume_m3=5, cargo_kind="BOX",
        pieces=4, piece_length_in=48, piece_width_in=40, piece_height_in=60,
        material_type="GENERAL", price=3000,
        ready_at=now - timedelta(hours=1), deliver_by=now + timedelta(hours=4),
        status="PICKED_UP", truck_id=t1.id, transfer_handover_code="445566",
    )
    db.add(b)
    db.flush()
    trip1 = Trip(truck_id=t1.id, status="ACTIVE")
    db.add(trip1)
    db.flush()
    db.add(Stop(trip_id=trip1.id, booking_id=b.id, type="DROP", lat=12.98, lng=77.62, seq=1, deliver_by=now + timedelta(hours=4), weight_kg=2000, volume_m3=5))
    db.commit()

    # Must succeed — NOT fail with "drop before pickup"
    res = transfer_booking_load(db, t1.id, b.id, t2.id, handover_photo_url="s3://us.jpg", handover_code="445566", now=now)
    assert res["to_truck_id"] == t2.id
    db.close()


def test_3_late_deadline_does_not_block_pickup_and_returns_late_warning():
    db = TestingSession()
    now = _utc_now()
    cust = SharedCustomer(name="Cust", phone="999")
    truck = Truck(
        reg_no="TR-V4-LATE", body_type="DRY_VAN", max_weight_kg=10000, max_volume_m3=40,
        cost_per_km=20, load_kg=0, load_m3=0, current_lat=12.97, current_lng=77.59,
        last_gps_at=now, documents_valid=True, status="ON_TRIP",
    )
    db.add_all([cust, truck])
    db.flush()
    b = Booking(
        customer_id=cust.id, pickup_lat=12.97, pickup_lng=77.59, drop_lat=12.98, drop_lng=77.62,
        weight_kg=1000, weight_lb=kg_to_lb(1000), volume_m3=5, material_type="GENERAL", price=1000,
        ready_at=now - timedelta(hours=5), deliver_by=now - timedelta(minutes=10),  # already late!
        status="ASSIGNED", truck_id=truck.id,
    )
    db.add(b)
    db.flush()
    trip = Trip(truck_id=truck.id, status="ACTIVE")
    db.add(trip)
    db.flush()
    s_pick = Stop(trip_id=trip.id, booking_id=b.id, type="PICKUP", lat=12.97, lng=77.59, seq=1, weight_kg=1000, volume_m3=5)
    s_drop = Stop(trip_id=trip.id, booking_id=b.id, type="DROP", lat=12.98, lng=77.62, seq=2, deliver_by=now - timedelta(minutes=10), weight_kg=1000, volume_m3=5)
    db.add_all([s_pick, s_drop])
    db.commit()

    res = complete_stop(db, s_pick.id, otp=b.pickup_otp, photo_url="s3://pick.jpg", now=now)
    assert res["status"] == "DONE"
    assert len(res.get("late_warnings", [])) == 1
    db.close()


def test_4_server_generated_handover_code_attempt_limit_and_photo_proof():
    db = TestingSession()
    now = _utc_now()
    cust = SharedCustomer(name="Cust", phone="9900112233")
    t1 = Truck(
        reg_no="TR-V4-CODE-BRK", body_type="DRY_VAN", max_weight_kg=10000, max_volume_m3=40,
        cost_per_km=20, load_kg=2000, load_m3=5, current_lat=12.97, current_lng=77.59,
        last_gps_at=now, documents_valid=True, status="BREAKDOWN", lifecycle_status="UNDER_REPAIR",
    )
    t2 = Truck(
        reg_no="TR-V4-CODE-RES", body_type="DRY_VAN", max_weight_kg=10000, max_volume_m3=40,
        cost_per_km=20, load_kg=0, load_m3=0, current_lat=12.97, current_lng=77.59,
        last_gps_at=now, documents_valid=True, status="IDLE", lifecycle_status="READY_TO_LOAD",
    )
    db.add_all([cust, t1, t2])
    db.flush()
    d2 = Driver(name="Rescue", phone="9988776655", licence_no="L-RES", licence_expiry="2030-12-31", truck_id=t2.id)
    b = Booking(
        customer_id=cust.id, pickup_lat=12.97, pickup_lng=77.59, drop_lat=12.98, drop_lng=77.62,
        weight_kg=2000, volume_m3=5, material_type="GENERAL", price=3000,
        ready_at=now - timedelta(hours=1), deliver_by=now + timedelta(hours=4),
        status="PICKED_UP", truck_id=t1.id,
    )
    db.add_all([d2, b])
    db.flush()
    trip1 = Trip(truck_id=t1.id, status="ACTIVE")
    db.add(trip1)
    db.flush()
    db.add(Stop(trip_id=trip1.id, booking_id=b.id, type="DROP", lat=12.98, lng=77.62, seq=1, deliver_by=now + timedelta(hours=4), weight_kg=2000, volume_m3=5))
    db.commit()
    t1_id, t2_id, b_id = t1.id, t2.id, b.id
    db.close()

    sent_codes = []
    with patch("app.routers.shared_truck.send_transfer_handover_otp", side_effect=lambda phone, code: sent_codes.append((phone, code)) or True):
        r_req = client.post(f"/api/v1/shared/trucks/{t1_id}/transfer/request-code", json={
            "booking_id": b_id, "to_truck_id": t2_id,
        })
    assert r_req.status_code == 200
    assert "code" not in r_req.json() and "handover_code" not in r_req.json()
    assert len(sent_codes) == 1
    code = sent_codes[0][1]

    # Schedule transfer onto t2 (adds COLLECT before DROP)
    r_sched = client.post(f"/api/v1/shared/trucks/{t1_id}/transfer", json={
        "booking_id": b_id, "to_truck_id": t2_id,
    })
    assert r_sched.status_code == 200
    collect_id = r_sched.json()["collect_stop_id"]

    # Wrong code 5 times -> 422, then 6th attempt even with right code -> 429
    for _ in range(5):
        r_bad = client.post(f"/api/v1/shared/stops/{collect_id}/complete", json={
            "otp": "wrong", "photo_url": "s3://proof.jpg",
        })
        assert r_bad.status_code == 422
    r_lock = client.post(f"/api/v1/shared/stops/{collect_id}/complete", json={
        "otp": code, "photo_url": "s3://proof.jpg",
    })
    assert r_lock.status_code == 429

    # New code does NOT reset attempts (still locked out)
    sent_codes.clear()
    db = TestingSession()
    b_obj = db.get(Booking, b_id)
    b_obj.transfer_code_sent_at = _utc_now() - timedelta(seconds=120)
    db.commit()
    db.close()
    with patch("app.routers.shared_truck.send_transfer_handover_otp", side_effect=lambda phone, code: sent_codes.append((phone, code)) or True):
        assert client.post(f"/api/v1/shared/trucks/{t1_id}/transfer/request-code", json={
            "booking_id": b_id, "to_truck_id": t2_id,
        }).status_code == 200
    r_still_locked = client.post(f"/api/v1/shared/stops/{collect_id}/complete", json={
        "otp": sent_codes[0][1], "photo_url": "s3://handover-proof.jpg",
    })
    assert r_still_locked.status_code == 429

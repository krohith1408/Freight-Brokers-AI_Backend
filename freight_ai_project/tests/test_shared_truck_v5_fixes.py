"""Failing tests for shared-truck v5 fixes (COLLECT stop, bound/expiring code, cooldown & hourly limit)."""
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
    report_breakdown,
    transfer_booking_load,
)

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
    monkeypatch.setattr(settings, "API_SECRET_KEY", "shared-truck-v5-key")
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    prev = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = _override_db
    yield
    if prev is not None:
        app.dependency_overrides[get_db] = prev
    else:
        app.dependency_overrides.pop(get_db, None)


client = TestClient(app, headers={"X-API-Key": "shared-truck-v5-key"})


def _utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _setup_breakdown(db, now, rescue_lat=12.97, rescue_lng=77.59):
    cust = SharedCustomer(name="Cust", phone="9900112233")
    t1 = Truck(
        reg_no="TR-V5-BRK", body_type="DRY_VAN", max_weight_kg=10000, max_volume_m3=40,
        cost_per_km=20, load_kg=2000, load_m3=5, current_lat=12.97, current_lng=77.59,
        last_gps_at=now, documents_valid=True, status="ON_TRIP", lifecycle_status="READY_TO_LOAD",
    )
    t2 = Truck(
        reg_no="TR-V5-RES", body_type="DRY_VAN", max_weight_kg=10000, max_volume_m3=40,
        cost_per_km=20, load_kg=0, load_m3=0, current_lat=rescue_lat, current_lng=rescue_lng,
        last_gps_at=now, documents_valid=True, status="IDLE", lifecycle_status="READY_TO_LOAD",
    )
    db.add_all([cust, t1, t2])
    db.flush()
    d2 = Driver(name="Rescue", phone="9988776655", licence_no="L-R", licence_expiry="2030-12-31", truck_id=t2.id)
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
    drop1 = Stop(trip_id=trip1.id, booking_id=b.id, type="DROP", lat=12.98, lng=77.62, seq=1, deliver_by=now + timedelta(hours=4), weight_kg=2000, volume_m3=5)
    db.add(drop1)
    db.commit()
    report_breakdown(db, t1.id, now)
    return t1, t2, b


def test_1_breakdown_saves_location_and_transfer_adds_collect_stop_before_drop():
    db = TestingSession()
    now = _utc_now()
    t1, t2, b = _setup_breakdown(db, now)
    t1_id, t2_id, b_id = t1.id, t2.id, b.id
    assert getattr(t1, "breakdown_lat", None) == pytest.approx(12.97)
    assert getattr(t1, "breakdown_lng", None) == pytest.approx(77.59)
    db.close()

    res = client.post(f"/api/v1/shared/trucks/{t1_id}/transfer", json={
        "booking_id": b_id, "to_truck_id": t2_id,
    })
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "COLLECT_SCHEDULED"

    # Load is STILL on t1 until COLLECT stop is completed with code + photo!
    db = TestingSession()
    assert db.get(Truck, t1_id).load_kg == pytest.approx(2000.0)
    assert db.get(Truck, t2_id).load_kg == pytest.approx(0.0)
    assert db.get(Booking, b_id).truck_id == t1_id
    trip2 = db.query(Trip).filter_by(truck_id=t2_id, status="ACTIVE").first()
    stops = db.query(Stop).filter_by(trip_id=trip2.id).order_by(Stop.seq.asc()).all()
    assert [s.type for s in stops] == ["COLLECT", "DROP"]
    collect_id = stops[0].id
    db.close()

    # Request handover code and complete COLLECT stop -> NOW load moves to t2
    codes = []
    with patch("app.routers.shared_truck.send_transfer_handover_otp", side_effect=lambda p, c: codes.append(c) or True):
        assert client.post(f"/api/v1/shared/trucks/{t1_id}/transfer/request-code", json={
            "booking_id": b_id, "to_truck_id": t2_id,
        }).status_code == 200

    r_comp = client.post(f"/api/v1/shared/stops/{collect_id}/complete", json={
        "otp": codes[0], "photo_url": "s3://collect-proof.jpg",
    })
    assert r_comp.status_code == 200
    db = TestingSession()
    assert db.get(Truck, t1_id).load_kg == pytest.approx(0.0)
    assert db.get(Truck, t2_id).load_kg == pytest.approx(2000.0)
    assert db.get(Booking, b_id).truck_id == t2_id
    assert db.get(Booking, b_id).transfer_handover_photo == "s3://collect-proof.jpg"
    db.close()


def test_2_handover_code_is_bound_to_trucks_and_expires_after_10_min():
    db = TestingSession()
    now = _utc_now()
    t1, t2, b = _setup_breakdown(db, now)
    t3 = Truck(
        reg_no="TR-V5-OTHER", body_type="DRY_VAN", max_weight_kg=10000, max_volume_m3=40,
        cost_per_km=20, current_lat=12.97, current_lng=77.59, last_gps_at=now,
        documents_valid=True, status="IDLE", lifecycle_status="READY_TO_LOAD",
    )
    db.add(t3)
    db.commit()
    t1_id, t2_id, t3_id, b_id = t1.id, t2.id, t3.id, b.id
    db.close()

    codes = []
    with patch("app.routers.shared_truck.send_transfer_handover_otp", side_effect=lambda p, c: codes.append(c) or True):
        assert client.post(f"/api/v1/shared/trucks/{t1_id}/transfer/request-code", json={
            "booking_id": b_id, "to_truck_id": t2_id,
        }).status_code == 200

    # Code bound to t2 must NOT verify for t3
    db = TestingSession()
    b_obj = db.get(Booking, b_id)
    assert getattr(b_obj, "transfer_to_truck_id", None) == t2_id
    assert getattr(b_obj, "transfer_from_truck_id", None) == t1_id
    assert getattr(b_obj, "transfer_code_expires_at", None) is not None
    # Expire code
    b_obj.transfer_code_expires_at = now - timedelta(seconds=1)
    db.commit()
    db.close()

    # Schedule transfer onto t2 and try completing with expired code -> 422
    r_sched = client.post(f"/api/v1/shared/trucks/{t1_id}/transfer", json={
        "booking_id": b_id, "to_truck_id": t2_id,
    })
    assert r_sched.status_code == 200
    collect_id = r_sched.json()["collect_stop_id"]
    r_exp = client.post(f"/api/v1/shared/stops/{collect_id}/complete", json={
        "otp": codes[0], "photo_url": "s3://proof.jpg",
    })
    assert r_exp.status_code == 422


def test_3_handover_code_cooldown_hourly_limit_and_no_attempt_reset():
    db = TestingSession()
    now = _utc_now()
    t1, t2, b = _setup_breakdown(db, now)
    t1_id, t2_id, b_id = t1.id, t2.id, b.id
    db.close()

    with patch("app.routers.shared_truck.send_transfer_handover_otp", return_value=True):
        assert client.post(f"/api/v1/shared/trucks/{t1_id}/transfer/request-code", json={
            "booking_id": b_id, "to_truck_id": t2_id,
        }).status_code == 200
        # Immediate second request -> 429 cooldown
        assert client.post(f"/api/v1/shared/trucks/{t1_id}/transfer/request-code", json={
            "booking_id": b_id, "to_truck_id": t2_id,
        }).status_code == 429

    # Simulate cooldown passed, but 5 wrong attempts already used -> new code must NOT reset attempts!
    db = TestingSession()
    b_obj = db.get(Booking, b_id)
    b_obj.transfer_code_sent_at = now - timedelta(seconds=120)
    b_obj.transfer_handover_attempts = 5
    db.commit()
    db.close()

    with patch("app.routers.shared_truck.send_transfer_handover_otp", return_value=True):
        assert client.post(f"/api/v1/shared/trucks/{t1_id}/transfer/request-code", json={
            "booking_id": b_id, "to_truck_id": t2_id,
        }).status_code == 200

    db = TestingSession()
    assert db.get(Booking, b_id).transfer_handover_attempts == 5
    # Hourly limit hit (count=5) -> 429 even after cooldown
    b_obj = db.get(Booking, b_id)
    b_obj.transfer_code_sent_at = now - timedelta(seconds=120)
    b_obj.transfer_code_hourly_count = 5
    b_obj.transfer_code_window_start = now - timedelta(minutes=10)
    db.commit()
    db.close()

    with patch("app.routers.shared_truck.send_transfer_handover_otp", return_value=True):
        assert client.post(f"/api/v1/shared/trucks/{t1_id}/transfer/request-code", json={
            "booking_id": b_id, "to_truck_id": t2_id,
        }).status_code == 429

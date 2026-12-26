"""Failing tests for the 5 shared-truck v3 fixes."""
from datetime import datetime, timedelta, timezone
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
    SharedCustomer,
    Stop,
    Trip,
    Truck,
)
from app.services.shared_truck.operations import (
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
    monkeypatch.setattr(settings, "API_SECRET_KEY", "shared-truck-v3-key")
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    prev = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = _override_db
    yield
    if prev is not None:
        app.dependency_overrides[get_db] = prev
    else:
        app.dependency_overrides.pop(get_db, None)


client = TestClient(app, headers={"X-API-Key": "shared-truck-v3-key"})


def _utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def test_1_complete_stop_rejects_overweight_actual_before_saving_and_leaves_db_unchanged():
    db = TestingSession()
    now = _utc_now()
    cust = SharedCustomer(name="Cust", phone="999")
    truck = Truck(
        reg_no="TR-PRESAVE-W", body_type="DRY_VAN", max_weight_kg=5000, max_volume_m3=40,
        cost_per_km=20, load_kg=2000, load_m3=5, current_lat=12.97, current_lng=77.59,
        last_gps_at=now, documents_valid=True, status="ON_TRIP",
    )
    db.add_all([cust, truck])
    db.flush()
    b1 = Booking(
        customer_id=cust.id, pickup_lat=12.97, pickup_lng=77.59, drop_lat=12.98, drop_lng=77.62,
        weight_kg=1000, weight_lb=kg_to_lb(1000), volume_m3=5, material_type="GENERAL", price=1000,
        ready_at=now, deliver_by=now + timedelta(hours=3), status="ASSIGNED", truck_id=truck.id,
    )
    b2 = Booking(
        customer_id=cust.id, pickup_lat=12.97, pickup_lng=77.59, drop_lat=12.99, drop_lng=77.65,
        weight_kg=2000, weight_lb=kg_to_lb(2000), volume_m3=5, material_type="GENERAL", price=1500,
        ready_at=now, deliver_by=now + timedelta(hours=4), status="ASSIGNED", truck_id=truck.id,
    )
    db.add_all([b1, b2])
    db.flush()
    trip = Trip(truck_id=truck.id, status="ACTIVE")
    db.add(trip)
    db.flush()
    s1_pick = Stop(trip_id=trip.id, booking_id=b1.id, type="PICKUP", lat=12.97, lng=77.59, seq=1, weight_kg=1000, volume_m3=5)
    s2_pick = Stop(trip_id=trip.id, booking_id=b2.id, type="PICKUP", lat=12.97, lng=77.60, seq=2, weight_kg=2000, volume_m3=5)
    s1_drop = Stop(trip_id=trip.id, booking_id=b1.id, type="DROP", lat=12.98, lng=77.62, seq=3, weight_kg=1000, volume_m3=5)
    db.add_all([s1_pick, s2_pick, s1_drop])
    db.commit()
    sid, otp, b1_id, t_id = s1_pick.id, b1.pickup_otp, b1.id, truck.id
    db.close()

    # actual_weight_kg=3500 => 2000 (onboard) + 3500 = 5500 > 5000 max_weight_kg!
    resp = client.post(f"/api/v1/shared/stops/{sid}/complete", json={
        "otp": otp,
        "photo_url": "s3://pick.jpg",
        "actual_weight_kg": 3500.0,
    })
    assert resp.status_code == 422

    db = TestingSession()
    b1_after = db.get(Booking, b1_id)
    t_after = db.get(Truck, t_id)
    assert b1_after.weight_kg == pytest.approx(1000.0)
    assert b1_after.weight_lb == pytest.approx(kg_to_lb(1000.0))
    assert b1_after.actual_weight_kg is None
    assert b1_after.volume_m3 == pytest.approx(5.0)
    assert b1_after.status == "ASSIGNED"
    assert t_after.load_kg == pytest.approx(2000.0)
    db.close()


def test_2_transfer_uses_full_route_and_deadline_check():
    db = TestingSession()
    now = _utc_now()
    cust = SharedCustomer(name="Cust", phone="999")
    t1 = Truck(
        reg_no="TR-BRK-DEADLINE", body_type="DRY_VAN", max_weight_kg=10000, max_volume_m3=40,
        cost_per_km=20, load_kg=2000, load_m3=5, current_lat=12.97, current_lng=77.59,
        last_gps_at=now, documents_valid=True, status="BREAKDOWN", lifecycle_status="UNDER_REPAIR",
    )
    # Rescue truck is far away / drop deadline is impossible (1 minute from now, ~130km away)
    t2 = Truck(
        reg_no="TR-RESCUE-LATE", body_type="DRY_VAN", max_weight_kg=10000, max_volume_m3=40,
        cost_per_km=20, load_kg=0, load_m3=0, current_lat=12.97, current_lng=77.59,
        last_gps_at=now, documents_valid=True, status="IDLE", lifecycle_status="READY_TO_LOAD",
    )
    db.add_all([cust, t1, t2])
    db.flush()
    b = Booking(
        customer_id=cust.id, pickup_lat=12.97, pickup_lng=77.59, drop_lat=12.2958, drop_lng=76.6394,
        weight_kg=2000, volume_m3=5, material_type="GENERAL", price=3000,
        ready_at=now - timedelta(hours=1), deliver_by=now + timedelta(minutes=1),
        status="PICKED_UP", truck_id=t1.id,
    )
    db.add(b)
    db.flush()
    trip1 = Trip(truck_id=t1.id, status="ACTIVE")
    db.add(trip1)
    db.flush()
    db.add(Stop(trip_id=trip1.id, booking_id=b.id, type="DROP", lat=12.2958, lng=76.6394, seq=1, deliver_by=now + timedelta(minutes=1), weight_kg=2000, volume_m3=5))
    db.commit()

    with pytest.raises(ProofVerificationError):
        transfer_booking_load(db, t1.id, b.id, t2.id, handover_photo_url="s3://handover.jpg", now=now)
    db.close()


def test_3_transfer_only_from_breakdown_and_requires_handover_proof():
    db = TestingSession()
    now = _utc_now()
    cust = SharedCustomer(name="Cust", phone="999")
    t1 = Truck(
        reg_no="TR-NOT-BRK", body_type="DRY_VAN", max_weight_kg=10000, max_volume_m3=40,
        cost_per_km=20, load_kg=2000, load_m3=5, current_lat=12.97, current_lng=77.59,
        last_gps_at=now, documents_valid=True, status="ON_TRIP", lifecycle_status="READY_TO_LOAD",
    )
    t2 = Truck(
        reg_no="TR-RESCUE-OK", body_type="DRY_VAN", max_weight_kg=10000, max_volume_m3=40,
        cost_per_km=20, load_kg=0, load_m3=0, current_lat=12.97, current_lng=77.59,
        last_gps_at=now, documents_valid=True, status="IDLE", lifecycle_status="READY_TO_LOAD",
    )
    db.add_all([cust, t1, t2])
    db.flush()
    b = Booking(
        customer_id=cust.id, pickup_lat=12.97, pickup_lng=77.59, drop_lat=12.98, drop_lng=77.62,
        weight_kg=2000, volume_m3=5, material_type="GENERAL", price=3000,
        ready_at=now - timedelta(hours=1), deliver_by=now + timedelta(hours=4),
        status="PICKED_UP", truck_id=t1.id,
    )
    db.add(b)
    db.flush()
    trip1 = Trip(truck_id=t1.id, status="ACTIVE")
    db.add(trip1)
    db.flush()
    db.add(Stop(trip_id=trip1.id, booking_id=b.id, type="DROP", lat=12.98, lng=77.62, seq=1, deliver_by=now + timedelta(hours=4), weight_kg=2000, volume_m3=5))
    db.commit()
    t1_id, t2_id, b_id = t1.id, t2.id, b.id
    db.close()

    # Reject transfer from non-BREAKDOWN truck
    r_not_brk = client.post(f"/api/v1/shared/trucks/{t1_id}/transfer", json={
        "booking_id": b_id, "to_truck_id": t2_id, "handover_photo_url": "s3://h.jpg",
    })
    assert r_not_brk.status_code == 422

    # Set BREAKDOWN, schedule COLLECT, then require photo + code when completing COLLECT
    db = TestingSession()
    db.get(Truck, t1_id).status = "BREAKDOWN"
    b_obj = db.get(Booking, b_id)
    b_obj.transfer_handover_code = "778899"
    b_obj.transfer_from_truck_id = t1_id
    b_obj.transfer_to_truck_id = t2_id
    b_obj.transfer_code_expires_at = _utc_now() + timedelta(minutes=10)
    db.commit()
    db.close()

    r_ok = client.post(f"/api/v1/shared/trucks/{t1_id}/transfer", json={
        "booking_id": b_id, "to_truck_id": t2_id,
    })
    assert r_ok.status_code == 200
    collect_id = r_ok.json()["collect_stop_id"]
    assert client.post(f"/api/v1/shared/stops/{collect_id}/complete", json={"otp": "778899", "photo_url": ""}).status_code == 422
    assert client.post(f"/api/v1/shared/stops/{collect_id}/complete", json={"otp": "778899", "photo_url": "s3://handover.jpg"}).status_code == 200


def test_4_offer_expiry_interval_is_a_few_seconds():
    assert getattr(settings, "SHARED_TRUCK_OFFER_EXPIRY_INTERVAL_SECONDS", 999) <= 10


def test_5_fake_sms_local_only_and_production_requires_sms_settings(monkeypatch, caplog):
    from app.services.shared_truck.notifications import (
        send_stop_otp,
        validate_sms_configuration,
    )

    monkeypatch.setattr(settings, "SHARED_TRUCK_SMS_ACCOUNT_SID", "")
    monkeypatch.setattr(settings, "SHARED_TRUCK_SMS_AUTH_TOKEN", "")
    monkeypatch.setattr(settings, "SHARED_TRUCK_SMS_FROM", "")

    # Production without SMS settings must fail startup validation
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "SHARED_TRUCK_SMS_FAKE_LOCAL", False)
    with pytest.raises(RuntimeError):
        validate_sms_configuration()

    # Production refuses fake SMS sender
    monkeypatch.setattr(settings, "SHARED_TRUCK_SMS_FAKE_LOCAL", True)
    with pytest.raises(RuntimeError):
        validate_sms_configuration()

    # Local with fake SMS enabled succeeds without logging the OTP
    monkeypatch.setattr(settings, "ENVIRONMENT", "local")
    monkeypatch.setattr(settings, "SHARED_TRUCK_SMS_FAKE_LOCAL", True)
    validate_sms_configuration()
    with caplog.at_level("INFO"):
        assert send_stop_otp("+15551234567", "pickup", "987654") is True
    assert "987654" not in caplog.text

"""Regression tests written before fixing each shared-truck audit bug."""
from datetime import datetime, timedelta, timezone
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.models.shared_truck import (
    Booking,
    Driver,
    LogisticsCompany,
    Offer,
    SharedCustomer,
    Stop,
    Trip,
    Truck,
)
from app.services.shared_truck.operations import (
    OfferStaleError,
    ProofVerificationError,
    accept_offer,
    cancel_booking,
    complete_stop,
    match_and_offer_booking,
    recommend_for_truck,
)
from app.services.shared_truck import us_truck_capacity as cap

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
    monkeypatch.setattr(settings, "API_SECRET_KEY", "shared-truck-audit-key")
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    prev = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = _override_db
    yield
    if prev is not None:
        app.dependency_overrides[get_db] = prev
    else:
        app.dependency_overrides.pop(get_db, None)


client = TestClient(app, headers={"X-API-Key": "shared-truck-audit-key"})


def _utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def test_single_place_unit_conversions_exist():
    assert cap.lb_to_kg(cap.kg_to_lb(100.0)) == pytest.approx(100.0)
    assert cap.cuin_to_m3(61023.7440947323) == pytest.approx(1.0)
    assert cap.gallons_to_m3(1.0) == pytest.approx(0.003785411784)
    assert cap.cuft_to_m3(cap.m3_to_cuft(2.5)) == pytest.approx(2.5)
    assert cap.km_to_miles(1.609344) == pytest.approx(1.0)


def test_cancel_after_pickup_return_drop_keeps_booking_cancelled():
    db = TestingSession()
    now = _utc_now()
    cust = SharedCustomer(name="Cust", phone="999")
    truck = Truck(
        reg_no="TR-CANCEL-DROP", body_type="DRY_VAN", max_weight_kg=10000, max_volume_m3=40,
        cost_per_km=20, load_kg=2000, load_m3=5, current_lat=12.97, current_lng=77.59,
        last_gps_at=now, documents_valid=True, status="ON_TRIP",
    )
    db.add_all([cust, truck])
    db.flush()
    b = Booking(
        customer_id=cust.id, pickup_lat=12.97, pickup_lng=77.59, drop_lat=12.98, drop_lng=77.62,
        weight_kg=2000, volume_m3=5, material_type="GENERAL", price=2000,
        ready_at=now - timedelta(hours=1), deliver_by=now + timedelta(hours=3),
        status="PICKED_UP", truck_id=truck.id,
    )
    db.add(b)
    db.flush()
    trip = Trip(truck_id=truck.id, status="ACTIVE", started_at=now)
    db.add(trip)
    db.flush()
    drop_stop = Stop(trip_id=trip.id, booking_id=b.id, type="DROP", lat=12.98, lng=77.62, seq=1)
    db.add(drop_stop)
    db.commit()

    res = cancel_booking(db, b.id, now)
    assert res["after_pickup"] is True
    assert res["status"] == "CANCELLED"
    # Space stays occupied until return drop completes
    db.refresh(truck)
    assert truck.load_kg == 2000

    complete_stop(db, drop_stop.id, otp=b.drop_otp, photo_url="s3://return.jpg", now=now)
    db.refresh(truck)
    db.refresh(b)
    assert truck.load_kg == 0
    assert b.status == "CANCELLED"
    db.close()


def test_cancel_delivered_booking_returns_409():
    db = TestingSession()
    cust = SharedCustomer(name="Cust", phone="999")
    db.add(cust)
    db.flush()
    now = _utc_now()
    b = Booking(
        customer_id=cust.id, pickup_lat=12.97, pickup_lng=77.59, drop_lat=12.98, drop_lng=77.62,
        weight_kg=100, volume_m3=1, material_type="GENERAL", price=100,
        ready_at=now, deliver_by=now + timedelta(hours=1), status="DELIVERED",
    )
    db.add(b)
    db.commit()
    bid = b.id
    db.close()

    resp = client.post(f"/api/v1/shared/bookings/{bid}/cancel")
    assert resp.status_code == 409


def test_under_repair_lifecycle_requeues_unpicked_and_flags_loaded():
    db = TestingSession()
    now = _utc_now()
    cust = SharedCustomer(name="Cust", phone="999")
    truck = Truck(
        reg_no="TR-REPAIR", body_type="DRY_VAN", max_weight_kg=10000, max_volume_m3=40,
        cost_per_km=20, load_kg=1000, load_m3=2, current_lat=12.97, current_lng=77.59,
        last_gps_at=now, documents_valid=True, status="ON_TRIP", lifecycle_status="READY_TO_LOAD",
    )
    db.add_all([cust, truck])
    db.flush()
    trip = Trip(truck_id=truck.id, status="ACTIVE")
    db.add(trip)
    db.flush()
    unpicked = Booking(
        customer_id=cust.id, pickup_lat=12.97, pickup_lng=77.59, drop_lat=12.98, drop_lng=77.62,
        weight_kg=500, volume_m3=1, material_type="GENERAL", price=500,
        ready_at=now, deliver_by=now + timedelta(hours=2), status="ASSIGNED", truck_id=truck.id,
    )
    loaded = Booking(
        customer_id=cust.id, pickup_lat=12.97, pickup_lng=77.59, drop_lat=12.98, drop_lng=77.62,
        weight_kg=1000, volume_m3=2, material_type="GENERAL", price=1000,
        ready_at=now, deliver_by=now + timedelta(hours=2), status="PICKED_UP", truck_id=truck.id,
    )
    db.add_all([unpicked, loaded])
    db.flush()
    db.add_all([
        Stop(trip_id=trip.id, booking_id=unpicked.id, type="PICKUP", lat=12.97, lng=77.59, seq=1),
        Stop(trip_id=trip.id, booking_id=unpicked.id, type="DROP", lat=12.98, lng=77.62, seq=2),
        Stop(trip_id=trip.id, booking_id=loaded.id, type="DROP", lat=12.98, lng=77.62, seq=3),
    ])
    db.commit()
    tid, uid, lid, trip_id = truck.id, unpicked.id, loaded.id, trip.id
    db.close()

    resp = client.patch(f"/api/v1/shared/trucks/{tid}/lifecycle", json={"lifecycle_status": "UNDER_REPAIR"})
    assert resp.status_code == 200

    db = TestingSession()
    assert db.get(Booking, uid).status == "WAITING"
    assert db.get(Booking, uid).truck_id is None
    assert "transfer" in (db.get(Booking, lid).notes or "").lower()
    remaining = db.query(Stop).filter(Stop.trip_id == trip_id, Stop.status != "DONE").all()
    assert [(s.booking_id, s.type) for s in remaining] == [(lid, "DROP")]
    db.close()


def test_only_one_active_trip_per_truck():
    db = TestingSession()
    now = _utc_now()
    truck = Truck(
        reg_no="TR-ONE-TRIP", body_type="DRY_VAN", max_weight_kg=10000, max_volume_m3=40,
        cost_per_km=20, current_lat=12.97, current_lng=77.59, last_gps_at=now,
        documents_valid=True, status="IDLE",
    )
    db.add(truck)
    db.commit()
    tid = truck.id
    db.close()

    r1 = client.post("/api/v1/shared/trips", json={"truck_id": tid, "end_lat": 13.0, "end_lng": 77.7})
    assert r1.status_code == 201
    r2 = client.post("/api/v1/shared/trips", json={"truck_id": tid, "end_lat": 13.1, "end_lng": 77.8})
    assert r2.status_code == 409

    # Also enforced at DB level via partial unique index
    db = TestingSession()
    db.add(Trip(truck_id=tid, status="ACTIVE"))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
    db.close()


def test_waiting_queue_and_accept_enforce_company_and_lifecycle_checks():
    db = TestingSession()
    now = _utc_now()
    company = LogisticsCompany(name="Suspended Fleet", status="ACTIVE")
    cust = SharedCustomer(name="Cust", phone="999")
    db.add_all([company, cust])
    db.flush()
    truck = Truck(
        reg_no="TR-COMP-CHECK", logistics_company_id=company.id, body_type="DRY_VAN",
        max_weight_kg=10000, max_volume_m3=40, cost_per_km=10,
        current_lat=12.97, current_lng=77.59, last_gps_at=now,
        documents_valid=True, status="IDLE", lifecycle_status="READY_TO_LOAD",
    )
    b = Booking(
        customer_id=cust.id, pickup_lat=12.97, pickup_lng=77.59, drop_lat=12.98, drop_lng=77.62,
        weight_kg=1000, volume_m3=2, material_type="GENERAL", price=5000,
        ready_at=now, deliver_by=now + timedelta(hours=3), status="WAITING",
    )
    db.add_all([truck, b])
    db.commit()

    # Suspend company: waiting queue must NOT recommend truck
    company.status = "SUSPENDED"
    db.commit()
    assert recommend_for_truck(db, truck, now) is None

    # Re-activate company, create offer, then suspend before accept -> accept must fail
    company.status = "ACTIVE"
    db.commit()
    m = match_and_offer_booking(db, b, now)
    assert m["status"] == "OFFERED"
    company.status = "SUSPENDED"
    db.commit()
    with pytest.raises(OfferStaleError):
        accept_offer(db, m["offer_id"], now)
    db.close()


def test_otp_attempt_limit_blocks_brute_force():
    db = TestingSession()
    now = _utc_now()
    cust = SharedCustomer(name="Cust", phone="999")
    truck = Truck(
        reg_no="TR-OTP-LIMIT", body_type="DRY_VAN", max_weight_kg=10000, max_volume_m3=40,
        cost_per_km=10, current_lat=12.97, current_lng=77.59, last_gps_at=now,
        documents_valid=True, status="ON_TRIP",
    )
    db.add_all([cust, truck])
    db.flush()
    b = Booking(
        customer_id=cust.id, pickup_lat=12.97, pickup_lng=77.59, drop_lat=12.98, drop_lng=77.62,
        weight_kg=1000, volume_m3=2, material_type="GENERAL", price=1000,
        ready_at=now, deliver_by=now + timedelta(hours=3), status="ASSIGNED", truck_id=truck.id,
    )
    db.add(b)
    db.flush()
    trip = Trip(truck_id=truck.id, status="ACTIVE")
    db.add(trip)
    db.flush()
    stop = Stop(trip_id=trip.id, booking_id=b.id, type="PICKUP", lat=12.97, lng=77.59, seq=1)
    db.add(stop)
    db.commit()
    correct_otp = b.pickup_otp
    stop_id = stop.id
    db.close()

    for _ in range(5):
        r = client.post(f"/api/v1/shared/stops/{stop_id}/complete", json={"otp": "wrong!", "photo_url": "s3://p.jpg"})
        assert r.status_code == 422

    # Even the RIGHT OTP is now locked out after 5 wrong attempts
    r_locked = client.post(f"/api/v1/shared/stops/{stop_id}/complete", json={"otp": correct_otp, "photo_url": "s3://p.jpg"})
    assert r_locked.status_code == 429


def test_tanker_pickup_updates_last_product_and_resets_cleaning():
    db = TestingSession()
    now = _utc_now()
    cust = SharedCustomer(name="Cust", phone="999")
    truck = Truck(
        reg_no="TR-TANK-PROD", body_type="TANKER", truck_type_code="TANKER_CHEMICAL",
        measured_payload_lb=45000, tank_compartments_gal=[7000],
        last_product="water", cleaning_recorded=True,
        max_weight_kg=25000, max_volume_m3=30, cost_per_km=20,
        current_lat=12.97, current_lng=77.59, last_gps_at=now,
        documents_valid=True, status="ON_TRIP",
    )
    db.add_all([cust, truck])
    db.flush()
    b = Booking(
        customer_id=cust.id, pickup_lat=12.97, pickup_lng=77.59, drop_lat=12.98, drop_lng=77.62,
        weight_kg=5000, weight_lb=11023.1, volume_m3=5, cargo_kind="TANK",
        gallons=1000, product="sulfuric_acid", material_type="LIQUID", price=5000,
        ready_at=now, deliver_by=now + timedelta(hours=3), status="ASSIGNED", truck_id=truck.id,
    )
    db.add(b)
    db.flush()
    trip = Trip(truck_id=truck.id, status="ACTIVE")
    db.add(trip)
    db.flush()
    stop = Stop(trip_id=trip.id, booking_id=b.id, type="PICKUP", lat=12.97, lng=77.59, seq=1)
    db.add(stop)
    db.commit()

    complete_stop(db, stop.id, otp=b.pickup_otp, photo_url="s3://tank.jpg", now=now)
    db.refresh(truck)
    assert truck.last_product == "sulfuric_acid"
    assert truck.cleaning_recorded is False
    db.close()


def test_input_validation_rejects_bad_coords_weights_and_compartments():
    assert client.post("/api/v1/shared/trucks", json={
        "reg_no": "BAD-W", "max_weight_kg": -10, "max_volume_m3": 10,
    }).status_code == 422
    assert client.post("/api/v1/shared/trucks", json={
        "reg_no": "BAD-COMP", "max_weight_kg": 10000, "max_volume_m3": 40,
        "truck_type_code": "TANKER_FUEL", "measured_payload_lb": 40000,
        "tank_compartments_gal": [3000, -100],
    }).status_code == 422
    assert client.post("/api/v1/shared/trips", json={
        "truck_id": "missing", "end_lat": 120, "end_lng": 0,
    }).status_code == 422
    assert client.post("/api/v1/shared/trucks/missing/location", json={
        "lat": -95, "lng": 0, "speed": -5,
    }).status_code == 422


def test_booking_price_is_calculated_on_server_and_z_utc_works():
    cust = client.post("/api/v1/shared/customers", json={"name": "Pricing Cust", "phone": "999"}).json()
    resp = client.post("/api/v1/shared/bookings", json={
        "customer_id": cust["id"],
        "pickup_lat": 12.9716, "pickup_lng": 77.5946,
        "drop_lat": 13.5, "drop_lng": 77.5946,
        "weight_kg": 2000, "volume_m3": 5,
        "material_type": "GENERAL",
        "price": 1.0,  # bogus client price must be ignored
        "ready_at": "2026-12-26T10:00:00Z",
        "deliver_by": "2026-12-26T16:00:00Z",
    })
    assert resp.status_code == 201
    booking = resp.json()["booking"]
    assert booking["price"] > 100.0
    assert booking["ready_at"].startswith("2026-12-26T10:00:00")
    assert booking["deliver_by"].startswith("2026-12-26T16:00:00")


def test_complete_stop_api_accepts_actual_measurements():
    db = TestingSession()
    now = _utc_now()
    cust = SharedCustomer(name="Cust", phone="999")
    truck = Truck(
        reg_no="TR-BOX-MEAS", body_type="DRY_VAN", truck_type_code="DRY_VAN_53",
        measured_payload_lb=45000, measured_length_in=630, measured_width_in=99,
        measured_height_in=108, measured_door_width_in=98, measured_door_height_in=105,
        max_weight_kg=25000, max_volume_m3=100, cost_per_km=20,
        current_lat=12.97, current_lng=77.59, last_gps_at=now,
        documents_valid=True, status="ON_TRIP",
    )
    db.add_all([cust, truck])
    db.flush()
    b = Booking(
        customer_id=cust.id, pickup_lat=12.97, pickup_lng=77.59, drop_lat=12.98, drop_lng=77.62,
        weight_kg=1000, weight_lb=2204.62, volume_m3=5, cargo_kind="BOX",
        pieces=2, piece_length_in=48, piece_width_in=40, piece_height_in=60,
        material_type="GENERAL", price=1000,
        ready_at=now, deliver_by=now + timedelta(hours=3), status="ASSIGNED", truck_id=truck.id,
    )
    db.add(b)
    db.flush()
    trip = Trip(truck_id=truck.id, status="ACTIVE")
    db.add(trip)
    db.flush()
    stop = Stop(trip_id=trip.id, booking_id=b.id, type="PICKUP", lat=12.97, lng=77.59, seq=1)
    db.add(stop)
    db.commit()
    stop_id, otp = stop.id, b.pickup_otp
    db.close()

    # Actual height 106 in exceeds DRY_VAN_53 door height (105 in) -> rejected
    r = client.post(f"/api/v1/shared/stops/{stop_id}/complete", json={
        "otp": otp,
        "photo_url": "s3://box.jpg",
        "actual_measurements": {"piece_height_in": 106},
    })
    assert r.status_code == 422

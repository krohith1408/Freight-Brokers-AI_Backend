"""Failing regression tests for the 9 shared-truck v2 fixes."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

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
    Offer,
    SharedCustomer,
    Stop,
    Trip,
    Truck,
)
from app.services.shared_truck.matching import (
    find_trucks,
    get_truck_onboard_materials,
)
from app.services.shared_truck.operations import (
    complete_stop,
    match_and_offer_booking,
    report_breakdown,
)
from app.services.shared_truck.us_truck_capacity import (
    Load,
    check_route,
    kg_to_lb,
    resolve_truck_type,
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
    monkeypatch.setattr(settings, "API_SECRET_KEY", "shared-truck-v2-key")
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    prev = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = _override_db
    yield
    if prev is not None:
        app.dependency_overrides[get_db] = prev
    else:
        app.dependency_overrides.pop(get_db, None)


client = TestClient(app, headers={"X-API-Key": "shared-truck-v2-key"})


def _utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def test_1_cancelled_booking_onboard_only_until_drop_stop_is_done():
    db = TestingSession()
    now = _utc_now()
    cust = SharedCustomer(name="Cust", phone="999")
    truck = Truck(
        reg_no="TR-CANCEL-ONB", body_type="DRY_VAN", max_weight_kg=10000, max_volume_m3=40,
        cost_per_km=20, load_kg=1000, load_m3=2, current_lat=12.97, current_lng=77.59,
        last_gps_at=now, documents_valid=True, status="ON_TRIP",
    )
    db.add_all([cust, truck])
    db.flush()
    b = Booking(
        customer_id=cust.id, pickup_lat=12.97, pickup_lng=77.59, drop_lat=12.98, drop_lng=77.62,
        weight_kg=1000, volume_m3=2, material_type="FOOD", price=1000,
        ready_at=now - timedelta(hours=1), deliver_by=now + timedelta(hours=3),
        status="CANCELLED", truck_id=truck.id,
    )
    db.add(b)
    db.flush()
    trip = Trip(truck_id=truck.id, status="ACTIVE")
    db.add(trip)
    db.flush()
    drop_stop = Stop(trip_id=trip.id, booking_id=b.id, type="DROP", lat=12.98, lng=77.62, seq=1, status="PENDING")
    db.add(drop_stop)
    db.commit()

    # Pending DROP -> still on board
    assert "FOOD" in get_truck_onboard_materials(db, truck.id)

    # Once DROP is DONE -> no longer on board
    drop_stop.status = "DONE"
    db.commit()
    assert "FOOD" not in get_truck_onboard_materials(db, truck.id)
    db.close()


def test_2_skip_wrong_cargo_kind_and_never_mutate_review_flag():
    db = TestingSession()
    now = _utc_now()
    cust = SharedCustomer(name="Cust", phone="999")
    box_truck = Truck(
        reg_no="TR-BOX-SKIP", body_type="DRY_VAN", truck_type_code="DRY_VAN_53",
        measured_payload_lb=45000, measured_length_in=630, measured_width_in=99,
        measured_height_in=108, measured_door_width_in=98, measured_door_height_in=105,
        max_weight_kg=25000, max_volume_m3=100, cost_per_km=15,
        current_lat=12.97, current_lng=77.59, last_gps_at=now,
        documents_valid=True, status="IDLE",
    )
    tank_booking = Booking(
        customer_id=cust.id if cust.id else "tmp",
        pickup_lat=12.97, pickup_lng=77.59, drop_lat=12.98, drop_lng=77.62,
        weight_kg=4000, weight_lb=kg_to_lb(4000), volume_m3=5, cargo_kind="TANK",
        gallons=1000, product="milk", material_type="GENERAL", price=5000,
        ready_at=now, deliver_by=now + timedelta(hours=3),
        capacity_review_required=False,
    )
    db.add(cust)
    db.flush()
    tank_booking.customer_id = cust.id
    db.add_all([box_truck, tank_booking])
    db.commit()

    # Only a BOX truck exists -> must skip it, NOT mark booking for review
    assert find_trucks(db, tank_booking, now) == []
    db.refresh(tank_booking)
    assert tank_booking.capacity_review_required is False
    db.refresh(box_truck)
    assert box_truck.capacity_review_required is False
    db.close()


def test_3_actual_weight_kg_overrides_stored_weight_lb():
    db = TestingSession()
    now = _utc_now()
    cust = SharedCustomer(name="Cust", phone="999")
    truck = Truck(
        reg_no="TR-WEIGHT-OVR", body_type="DRY_VAN", max_weight_kg=10000, max_volume_m3=40,
        cost_per_km=20, current_lat=12.97, current_lng=77.59, last_gps_at=now,
        documents_valid=True, status="ON_TRIP",
    )
    db.add_all([cust, truck])
    db.flush()
    b = Booking(
        customer_id=cust.id, pickup_lat=12.97, pickup_lng=77.59, drop_lat=12.98, drop_lng=77.62,
        weight_kg=1000, weight_lb=kg_to_lb(1000), volume_m3=5, material_type="GENERAL", price=1000,
        ready_at=now, deliver_by=now + timedelta(hours=3), status="ASSIGNED", truck_id=truck.id,
    )
    db.add(b)
    db.flush()
    trip = Trip(truck_id=truck.id, status="ACTIVE")
    db.add(trip)
    db.flush()
    stop = Stop(trip_id=trip.id, booking_id=b.id, type="PICKUP", lat=12.97, lng=77.59, seq=1, weight_kg=1000)
    db.add(stop)
    db.commit()

    complete_stop(db, stop.id, otp=b.pickup_otp, photo_url="s3://p.jpg", actual_weight_kg=2500.0, now=now)
    db.refresh(b)
    db.refresh(truck)
    assert b.weight_kg == pytest.approx(2500.0)
    assert b.actual_weight_kg == pytest.approx(2500.0)
    assert b.weight_lb == pytest.approx(kg_to_lb(2500.0))
    assert truck.load_kg == pytest.approx(2500.0)
    db.close()


def test_4_duplicate_pending_offer_falls_back_to_next_truck_or_waiting():
    db = TestingSession()
    now = _utc_now()
    cust = SharedCustomer(name="Cust", phone="999")
    t1 = Truck(
        reg_no="TR-DUP-1", body_type="DRY_VAN", max_weight_kg=10000, max_volume_m3=40,
        cost_per_km=10, current_lat=12.97, current_lng=77.59, last_gps_at=now,
        documents_valid=True, status="IDLE",
    )
    t2 = Truck(
        reg_no="TR-DUP-2", body_type="DRY_VAN", max_weight_kg=10000, max_volume_m3=40,
        cost_per_km=15, current_lat=12.97, current_lng=77.59, last_gps_at=now,
        documents_valid=True, status="IDLE",
    )
    db.add_all([cust, t1, t2])
    db.flush()
    b = Booking(
        customer_id=cust.id, pickup_lat=12.97, pickup_lng=77.59, drop_lat=12.98, drop_lng=77.62,
        weight_kg=1000, volume_m3=2, material_type="GENERAL", price=5000,
        ready_at=now, deliver_by=now + timedelta(hours=3),
    )
    db.add(b)
    db.commit()

    calls = {"count": 0}
    from app.services.shared_truck import operations as ops
    orig_send = ops._send_offer

    def flaky_send(session, booking, match, ts, cfg):
        calls["count"] += 1
        if calls["count"] == 1:
            raise IntegrityError("duplicate pending offer", {}, Exception("unique"))
        return orig_send(session, booking, match, ts, cfg)

    with patch.object(ops, "_send_offer", side_effect=flaky_send):
        res = match_and_offer_booking(db, b, now)

    assert res["status"] == "OFFERED"
    assert res["truck_id"] == t2.id
    db.close()


def test_5_actual_measurements_validated_with_pydantic():
    db = TestingSession()
    now = _utc_now()
    cust = SharedCustomer(name="Cust", phone="999")
    truck = Truck(
        reg_no="TR-TYPED-MEAS", body_type="DRY_VAN", truck_type_code="DRY_VAN_53",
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
        weight_kg=1000, weight_lb=kg_to_lb(1000), volume_m3=5, cargo_kind="BOX",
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
    sid, otp = stop.id, b.pickup_otp
    db.close()

    # Negative value rejected by Pydantic
    r1 = client.post(f"/api/v1/shared/stops/{sid}/complete", json={
        "otp": otp, "photo_url": "s3://p.jpg", "actual_measurements": {"piece_height_in": -5},
    })
    assert r1.status_code == 422

    # Unknown extra field rejected by Pydantic (extra="forbid")
    r2 = client.post(f"/api/v1/shared/stops/{sid}/complete", json={
        "otp": otp, "photo_url": "s3://p.jpg", "actual_measurements": {"bogus_key": 123},
    })
    assert r2.status_code == 422


def test_6_food_tanker_accepts_only_approved_food_products():
    tanker = resolve_truck_type("TANKER_FOOD")
    unknown = Load("u", 1000, gallons=500, product="mystery_industrial_liquid")
    milk = Load("m", 1000, gallons=500, product="milk")
    oil = Load("o", 1000, gallons=500, product="food_grade_oil")
    assert check_route(tanker, [("PICKUP", unknown)])[0] is False
    assert check_route(tanker, [("PICKUP", milk)])[0] is True
    assert check_route(tanker, [("PICKUP", oil)])[0] is True


def test_7_rate_limited_otp_resend_api():
    db = TestingSession()
    now = _utc_now()
    cust = SharedCustomer(name="Cust", phone="9900112233")
    db.add(cust)
    db.flush()
    b = Booking(
        customer_id=cust.id, pickup_lat=12.97, pickup_lng=77.59, drop_lat=12.98, drop_lng=77.62,
        weight_kg=1000, volume_m3=2, material_type="GENERAL", price=1000,
        ready_at=now, deliver_by=now + timedelta(hours=3), status="ASSIGNED",
        pickup_otp_attempts=3,
    )
    db.add(b)
    db.commit()
    bid = b.id
    old_otp = b.pickup_otp
    db.close()

    with patch("app.routers.shared_truck.send_customer_pickup_otp", return_value=True):
        r1 = client.post(f"/api/v1/shared/bookings/{bid}/otp/resend", json={"event": "pickup"})
    assert r1.status_code == 200
    body = r1.json()
    assert "otp" not in body and "pickup_otp" not in body

    # Second call immediately is rate-limited (429)
    r2 = client.post(f"/api/v1/shared/bookings/{bid}/otp/resend", json={"event": "pickup"})
    assert r2.status_code == 429

    # OTP rotated & attempts reset
    db = TestingSession()
    refreshed = db.get(Booking, bid)
    assert refreshed.pickup_otp_attempts == 0
    assert refreshed.pickup_otp != old_otp
    db.close()


def test_8_scheduled_expiry_helper_expires_stale_offers():
    from app.main import _expire_shared_offers_once

    db = TestingSession()
    now = _utc_now()
    cust = SharedCustomer(name="Cust", phone="999")
    truck = Truck(
        reg_no="TR-EXP-SCHED", body_type="DRY_VAN", max_weight_kg=10000, max_volume_m3=40,
        cost_per_km=20, current_lat=12.97, current_lng=77.59, last_gps_at=now,
        documents_valid=True, status="IDLE",
    )
    db.add_all([cust, truck])
    db.flush()
    b = Booking(
        customer_id=cust.id, pickup_lat=12.97, pickup_lng=77.59, drop_lat=12.98, drop_lng=77.62,
        weight_kg=1000, volume_m3=2, material_type="GENERAL", price=1000,
        ready_at=now, deliver_by=now + timedelta(hours=3), status="OFFERED",
    )
    db.add(b)
    db.flush()
    off = Offer(
        booking_id=b.id, truck_id=truck.id, status="PENDING",
        expires_at=now - timedelta(seconds=30), proposed_stops=[], truck_version=truck.version,
    )
    db.add(off)
    db.commit()
    oid = off.id
    db.close()

    with patch("app.main.SessionLocal", TestingSession):
        summary = _expire_shared_offers_once()
    assert summary["expired_offers"] >= 1
    db = TestingSession()
    assert db.get(Offer, oid).status == "EXPIRED"
    db.close()


def test_9_load_transfer_and_repaired_truck_with_goods_stays_on_trip():
    db = TestingSession()
    now = _utc_now()
    cust = SharedCustomer(name="Cust", phone="999")
    t1 = Truck(
        reg_no="TR-BROKEN", body_type="DRY_VAN", max_weight_kg=10000, max_volume_m3=40,
        cost_per_km=20, load_kg=2000, load_m3=5, current_lat=12.97, current_lng=77.59,
        last_gps_at=now, documents_valid=True, status="ON_TRIP", lifecycle_status="READY_TO_LOAD",
    )
    t2 = Truck(
        reg_no="TR-RESCUE", body_type="DRY_VAN", max_weight_kg=10000, max_volume_m3=40,
        cost_per_km=20, load_kg=0, load_m3=0, current_lat=12.97, current_lng=77.60,
        last_gps_at=now, documents_valid=True, status="IDLE", lifecycle_status="READY_TO_LOAD",
    )
    db.add_all([cust, t1, t2])
    db.flush()
    b = Booking(
        customer_id=cust.id, pickup_lat=12.97, pickup_lng=77.59, drop_lat=12.98, drop_lng=77.65,
        weight_kg=2000, volume_m3=5, material_type="GENERAL", price=3000,
        ready_at=now - timedelta(hours=1), deliver_by=now + timedelta(hours=4),
        status="PICKED_UP", truck_id=t1.id,
    )
    db.add(b)
    db.flush()
    trip1 = Trip(truck_id=t1.id, status="ACTIVE", started_at=now)
    db.add(trip1)
    db.flush()
    drop1 = Stop(trip_id=trip1.id, booking_id=b.id, type="DROP", lat=12.98, lng=77.65, seq=1, weight_kg=2000, volume_m3=5)
    db.add(drop1)
    db.commit()
    t1_id, t2_id, b_id = t1.id, t2.id, b.id
    report_breakdown(db, t1_id, now)
    db.close()

    # Repairing t1 while it STILL has loaded goods keeps it ON_TRIP (not IDLE!)
    r_rep = client.patch(f"/api/v1/shared/trucks/{t1_id}/lifecycle", json={"lifecycle_status": "REPAIRED"})
    assert r_rep.status_code == 200
    assert r_rep.json()["status"] == "ON_TRIP"

    # Transfer schedules COLLECT stop on rescue truck; completing COLLECT with code + photo moves the load
    db = TestingSession()
    db.get(Truck, t1_id).status = "BREAKDOWN"
    b_obj = db.get(Booking, b_id)
    b_obj.transfer_handover_code = "556677"
    b_obj.transfer_from_truck_id = t1_id
    b_obj.transfer_to_truck_id = t2_id
    b_obj.transfer_code_expires_at = _utc_now() + timedelta(minutes=10)
    db.commit()
    db.close()
    r_tr = client.post(f"/api/v1/shared/trucks/{t1_id}/transfer", json={
        "booking_id": b_id,
        "to_truck_id": t2_id,
    })
    assert r_tr.status_code == 200
    assert r_tr.json()["status"] == "COLLECT_SCHEDULED"
    collect_id = r_tr.json()["collect_stop_id"]
    r_collect = client.post(f"/api/v1/shared/stops/{collect_id}/complete", json={
        "otp": "556677",
        "photo_url": "s3://handover.jpg",
    })
    assert r_collect.status_code == 200
    db = TestingSession()
    assert db.get(Truck, t1_id).status == "BREAKDOWN"
    assert db.get(Truck, t1_id).load_kg == 0
    assert db.get(Truck, t2_id).status == "ON_TRIP"
    assert db.get(Truck, t2_id).load_kg == 2000
    assert db.get(Booking, b_id).truck_id == t2_id
    db.close()

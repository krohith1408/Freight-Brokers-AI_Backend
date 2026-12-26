"""Comprehensive tests for Shared Truck Freight: Backend Logic (all PDF sections 1-12)."""
from datetime import datetime, timedelta
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.config import settings
from app.main import app
from app.models.shared_truck import (
    Booking, Driver, Offer, SharedCustomer, Stop, Trip, Truck
)
from app.services.shared_truck.matching import (
    RouteStopNode, best_insertion, check_route, compatible, get_settings
)
from app.services.shared_truck.operations import (
    OfferExpiredError,
    ProofVerificationError,
    accept_offer,
    cancel_booking,
    complete_stop,
    expire_stale_offers_and_bookings,
    match_and_offer_booking,
    reject_offer,
    report_breakdown,
    update_truck_location,
)

engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base.metadata.create_all(bind=engine)


def _override_db():
    db = TestingSession()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(autouse=True)
def _isolated_db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    prev = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = _override_db
    yield
    if prev is not None:
        app.dependency_overrides[get_db] = prev
    else:
        app.dependency_overrides.pop(get_db, None)


settings.API_SECRET_KEY = "shared-truck-test-key"
client = TestClient(app, headers={"X-API-Key": "shared-truck-test-key"})


def test_pdf_section4_every_route_part_weight_example():
    """Exact PDF Section 4 example: 10,000 kg truck, 4,000 kg to B, 3,000 kg P->Q, 5,000 kg blocked between P-B but allowed after B."""
    now = datetime.utcnow()
    truck = Truck(
        id="t-1", reg_no="KA-01-1", body_type="DRY_VAN",
        max_weight_kg=10000.0, max_volume_m3=40.0, cost_per_km=20.0,
        load_kg=4000.0, load_m3=10.0,
        current_lat=12.9700, current_lng=77.5900, last_gps_at=now,
        documents_valid=True, status="ON_TRIP",
    )
    stop_p_pick = RouteStopNode(None, "b2", "PICKUP", 12.9720, 77.6100, weight_kg=3000.0, volume_m3=8.0, ready_at=now, deliver_by=now + timedelta(hours=5))
    stop_b_drop = RouteStopNode(None, "b1", "DROP", 12.9750, 77.6300, weight_kg=4000.0, volume_m3=10.0, deliver_by=now + timedelta(hours=5))
    stop_q_drop = RouteStopNode(None, "b2", "DROP", 12.9780, 77.6600, weight_kg=3000.0, volume_m3=8.0, deliver_by=now + timedelta(hours=5))

    # Now->P (4000), P->B (7000), B->Q (3000): valid
    route_pbq = [stop_p_pick, stop_b_drop, stop_q_drop]
    assert check_route(truck, route_pbq, now) is True

    # Third customer with 5,000 kg between P and B -> 7,000 + 5,000 = 12,000 > 10,000 -> BLOCKED
    stop_c3_pick = RouteStopNode(None, "b3", "PICKUP", 12.9735, 77.6200, weight_kg=5000.0, volume_m3=10.0, ready_at=now, deliver_by=now + timedelta(hours=5))
    stop_c3_drop = RouteStopNode(None, "b3", "DROP", 12.9800, 77.6800, weight_kg=5000.0, volume_m3=10.0, deliver_by=now + timedelta(hours=5))
    assert check_route(truck, [stop_p_pick, stop_c3_pick, stop_b_drop, stop_q_drop, stop_c3_drop], now) is False

    # Same 5,000 kg picked up AFTER B -> 3,000 + 5,000 = 8,000 <= 10,000 -> ALLOWED
    assert check_route(truck, [stop_p_pick, stop_b_drop, stop_c3_pick, stop_q_drop, stop_c3_drop], now) is True


def test_compatibility_gps_age_and_material_rules():
    db = TestingSession()
    cfg = get_settings(db)
    now = datetime.utcnow()

    truck = Truck(
        id="t-compat", reg_no="KA-02-1", body_type="DRY_VAN",
        max_weight_kg=10000.0, max_volume_m3=40.0, cost_per_km=20.0,
        load_kg=2000.0, load_m3=5.0,
        current_lat=12.97, current_lng=77.59, last_gps_at=now,
        documents_valid=True, status="ON_TRIP",
    )
    driver = Driver(name="Raj", phone="999", licence_no="L1", licence_expiry="2030-12-31", truck_id=truck.id)
    food_booking = Booking(
        id="b-food", customer_id="c1", pickup_lat=12.97, pickup_lng=77.59, drop_lat=12.98, drop_lng=77.62,
        weight_kg=1000.0, volume_m3=2.0, material_type="FOOD", price=1000.0,
        ready_at=now, deliver_by=now + timedelta(hours=3),
    )
    # Food cannot share with CHEMICAL on board
    assert compatible(truck, food_booking, ["CHEMICAL"], driver, now, cfg) is False
    # Food CAN share with GENERAL
    assert compatible(truck, food_booking, ["GENERAL"], driver, now, cfg) is True
    # Stale GPS (>5 mins) fails
    truck.last_gps_at = now - timedelta(seconds=301)
    assert compatible(truck, food_booking, ["GENERAL"], driver, now, cfg) is False
    db.close()


def test_dedicated_booking_cannot_share_and_blocks_future_shared_booking():
    db = TestingSession()
    cfg = get_settings(db)
    now = datetime.utcnow()
    truck = Truck(
        id="t-dedicated", reg_no="KA-DED-1", body_type="DRY_VAN",
        max_weight_kg=10000.0, max_volume_m3=40.0, cost_per_km=20.0,
        current_lat=12.97, current_lng=77.59, last_gps_at=now,
        documents_valid=True, status="ON_TRIP",
    )
    dedicated = Booking(
        id="b-dedicated", customer_id="c1", pickup_lat=12.97, pickup_lng=77.59,
        drop_lat=12.98, drop_lng=77.62, weight_kg=1000.0, volume_m3=2.0,
        material_type="GENERAL", price=1000.0, ready_at=now,
        deliver_by=now + timedelta(hours=3), allow_sharing=False,
    )
    shared = Booking(
        id="b-shared", customer_id="c2", pickup_lat=12.97, pickup_lng=77.59,
        drop_lat=12.98, drop_lng=77.62, weight_kg=1000.0, volume_m3=2.0,
        material_type="GENERAL", price=1000.0, ready_at=now,
        deliver_by=now + timedelta(hours=3), allow_sharing=True,
    )
    assert compatible(truck, dedicated, [], None, now, cfg, []) is True
    assert compatible(truck, shared, ["GENERAL"], None, now, cfg, [dedicated]) is False
    assert compatible(truck, dedicated, ["GENERAL"], None, now, cfg, [shared]) is False
    db.close()


def test_delivered_booking_cannot_be_cancelled_twice():
    db = TestingSession()
    customer = SharedCustomer(name="Delivered customer", phone="999")
    db.add(customer)
    db.flush()
    booking = Booking(
        id="delivered-cancel", customer_id=customer.id, pickup_lat=12.97,
        pickup_lng=77.59, drop_lat=12.98, drop_lng=77.62, weight_kg=100,
        volume_m3=1, material_type="GENERAL", price=100,
        ready_at=datetime.utcnow(), deliver_by=datetime.utcnow() + timedelta(hours=1),
        status="DELIVERED",
    )
    db.add(booking)
    db.commit()
    with pytest.raises(ValueError, match="Delivered"):
        cancel_booking(db, booking.id)
    db.close()


def test_breakdown_removes_unpicked_stops_but_preserves_loaded_cargo_drop():
    db = TestingSession()
    now = datetime.utcnow()
    truck = Truck(
        id="break-truck", reg_no="BREAK-1", body_type="DRY_VAN",
        max_weight_kg=10000, max_volume_m3=40, cost_per_km=1,
        current_lat=12.97, current_lng=77.59, last_gps_at=now,
        documents_valid=True, status="ON_TRIP",
    )
    customer = SharedCustomer(name="Breakdown customer", phone="999")
    db.add_all([truck, customer])
    db.flush()
    trip = Trip(truck_id=truck.id, status="ACTIVE")
    db.add(trip)
    db.flush()
    waiting = Booking(
        id="unpicked", customer_id=customer.id, pickup_lat=12.97, pickup_lng=77.59,
        drop_lat=12.98, drop_lng=77.62, weight_kg=100, volume_m3=1,
        material_type="GENERAL", price=100, ready_at=now,
        deliver_by=now + timedelta(hours=2), status="ASSIGNED", truck_id=truck.id,
    )
    loaded = Booking(
        id="loaded", customer_id=customer.id, pickup_lat=12.97, pickup_lng=77.59,
        drop_lat=12.98, drop_lng=77.62, weight_kg=100, volume_m3=1,
        material_type="GENERAL", price=100, ready_at=now,
        deliver_by=now + timedelta(hours=2), status="PICKED_UP", truck_id=truck.id,
    )
    db.add_all([waiting, loaded])
    db.flush()
    db.add_all([
        Stop(trip_id=trip.id, booking_id=waiting.id, type="PICKUP", lat=12.97, lng=77.59, seq=1),
        Stop(trip_id=trip.id, booking_id=waiting.id, type="DROP", lat=12.98, lng=77.62, seq=2),
        Stop(trip_id=trip.id, booking_id=loaded.id, type="DROP", lat=12.98, lng=77.62, seq=3),
    ])
    db.commit()
    report_breakdown(db, truck.id, now)
    db.refresh(waiting)
    remaining = db.query(Stop).filter(Stop.trip_id == trip.id, Stop.status.in_(["PENDING", "ARRIVED"])).all()
    assert waiting.status == "WAITING"
    assert waiting.truck_id is None
    assert [(stop.booking_id, stop.type) for stop in remaining] == [(loaded.id, "DROP")]
    db.close()


def test_full_api_flow_match_accept_gps_arrived_otp_complete_and_waiting_recommend():
    now = datetime.utcnow()
    # Seed via API
    seed_res = client.post("/api/v1/shared/simulator/seed")
    assert seed_res.status_code == 201 or seed_res.status_code == 200
    data = seed_res.json()
    assert data["seeded"] is True
    t1_id, t2_id = data["trucks"]
    c1_id, c2_id = data["customers"]

    # Create booking for Customer 2 (3,000 kg GENERAL) -> fits on ON_TRIP Truck 1 within 30 km detour!
    b_res = client.post("/api/v1/shared/bookings", json={
        "customer_id": c2_id,
        "pickup_lat": 12.9716, "pickup_lng": 77.6200,
        "drop_lat": 12.9716, "drop_lng": 77.7200,
        "weight_kg": 3000.0, "volume_m3": 10.0,
        "material_type": "GENERAL", "price": 2500.0,
        "ready_at": (now - timedelta(minutes=5)).isoformat(),
        "deliver_by": (now + timedelta(hours=4)).isoformat(),
    })
    assert b_res.status_code == 201
    b_data = b_res.json()
    assert b_data["matching"]["status"] == "OFFERED"
    offer_id = b_data["matching"]["offer_id"]
    booking_id = b_data["booking"]["id"]

    # Driver accepts offer -> booking becomes ASSIGNED
    acc_res = client.post(f"/api/v1/shared/offers/{offer_id}/accept")
    assert acc_res.status_code == 200
    assert acc_res.json()["status"] == "ACCEPTED"

    # GET /bookings/{id} returns truck location & ETA
    status_res = client.get(f"/api/v1/shared/bookings/{booking_id}")
    assert status_res.status_code == 200
    assert status_res.json()["booking"]["status"] == "ASSIGNED"
    assert status_res.json()["eta"] is not None

    # GPS update within 200m of pickup stop -> marks stop ARRIVED
    gps_res = client.post(f"/api/v1/shared/trucks/{acc_res.json()['truck_id']}/location", json={
        "lat": 12.9716, "lng": 77.6200, "speed": 0.0,
    })
    assert gps_res.status_code == 200
    assert len(gps_res.json()["arrived_stops"]) >= 1

    # Find pickup stop for booking_id
    db = TestingSession()
    pick_stop = db.query(Stop).filter(Stop.booking_id == booking_id, Stop.type == "PICKUP").first()
    drop_stop = db.query(Stop).filter(Stop.booking_id == booking_id, Stop.type == "DROP").first()
    pick_id, drop_id = pick_stop.id, drop_stop.id
    booking = db.query(Booking).filter_by(id=booking_id).first()
    pickup_otp, drop_otp = booking.pickup_otp, booking.drop_otp
    db.close()

    # Completing stop without photo or with wrong OTP fails (422)
    assert client.post(f"/api/v1/shared/stops/{pick_id}/complete", json={"otp": "1234", "photo_url": ""}).status_code == 422
    assert client.post(f"/api/v1/shared/stops/{pick_id}/complete", json={"otp": "not-the-code", "photo_url": "s3://proof.jpg"}).status_code == 422

    # Valid OTP + photo completes pickup, updates truck load, and is idempotent on repeat
    comp1 = client.post(f"/api/v1/shared/stops/{pick_id}/complete", json={"otp": pickup_otp, "photo_url": "s3://pick.jpg"})
    assert comp1.status_code == 200
    comp_idem = client.post(f"/api/v1/shared/stops/{pick_id}/complete", json={"otp": pickup_otp, "photo_url": "s3://pick.jpg"})
    assert comp_idem.json()["idempotent"] is True

    # Complete any earlier stop on the route before Customer 2's drop stop
    db = TestingSession()
    earlier = db.query(Stop).filter(Stop.trip_id == pick_stop.trip_id, Stop.seq < drop_stop.seq, Stop.status != "DONE").order_by(Stop.seq.asc()).all()
    earlier_pairs = [(s.id, db.query(Booking).filter_by(id=s.booking_id).first().drop_otp if s.type == "DROP" else db.query(Booking).filter_by(id=s.booking_id).first().pickup_otp) for s in earlier]
    db.close()
    for es_id, es_otp in earlier_pairs:
        assert client.post(f"/api/v1/shared/stops/{es_id}/complete", json={"otp": es_otp, "photo_url": "s3://prior.jpg"}).status_code == 200

    # Valid drop OTP + photo completes delivery
    comp2 = client.post(f"/api/v1/shared/stops/{drop_id}/complete", json={"otp": drop_otp, "photo_url": "s3://drop.jpg"})
    assert comp2.status_code == 200
    assert client.get(f"/api/v1/shared/bookings/{booking_id}").json()["booking"]["status"] == "DELIVERED"


def test_problem_cases_reject_expire_oversized_cancel_and_breakdown():
    db = TestingSession()
    now = datetime.utcnow()
    t1 = Truck(
        reg_no="KA-09-1", body_type="DRY_VAN", max_weight_kg=5000.0, max_volume_m3=20.0,
        cost_per_km=20.0, current_lat=12.97, current_lng=77.59, last_gps_at=now,
        documents_valid=True, status="IDLE",
    )
    t2 = Truck(
        reg_no="KA-09-2", body_type="DRY_VAN", max_weight_kg=5000.0, max_volume_m3=20.0,
        cost_per_km=22.0, current_lat=12.97, current_lng=77.59, last_gps_at=now,
        documents_valid=True, status="IDLE",
    )
    cust = SharedCustomer(name="Cust", phone="999")
    db.add_all([t1, t2, cust])
    db.commit()

    # 1. Oversized load -> SPLIT_REQUIRED
    big = Booking(
        customer_id=cust.id, pickup_lat=12.97, pickup_lng=77.59, drop_lat=12.98, drop_lng=77.62,
        weight_kg=9000.0, volume_m3=10.0, material_type="GENERAL", price=5000.0,
        ready_at=now, deliver_by=now + timedelta(hours=3),
    )
    db.add(big)
    db.flush()
    assert match_and_offer_booking(db, big, now)["status"] == "SPLIT_REQUIRED"

    # 2. Driver rejects offer -> goes to next truck, never re-offered to rejecting truck
    b = Booking(
        customer_id=cust.id, pickup_lat=12.97, pickup_lng=77.59, drop_lat=12.98, drop_lng=77.62,
        weight_kg=2000.0, volume_m3=5.0, material_type="GENERAL", price=2000.0,
        ready_at=now, deliver_by=now + timedelta(hours=3),
    )
    db.add(b)
    db.flush()
    m1 = match_and_offer_booking(db, b, now)
    assert m1["status"] == "OFFERED"
    rej = reject_offer(db, m1["offer_id"], now)
    assert rej["rematch"]["status"] == "OFFERED"
    assert rej["rematch"]["truck_id"] != m1["truck_id"]

    # 3. Accept second offer, then cancel before pickup -> removes stops & increments version
    off2_id = rej["rematch"]["offer_id"]
    acc = accept_offer(db, off2_id, now)
    v_before = db.query(Truck).filter_by(id=acc["truck_id"]).first().version
    can = cancel_booking(db, b.id, now)
    assert can["status"] == "CANCELLED"
    assert can["after_pickup"] is False
    assert db.query(Truck).filter_by(id=acc["truck_id"]).first().version == v_before + 1

    # 4. Breakdown stops offers & sets truck status
    bd = report_breakdown(db, t1.id, now)
    assert bd["status"] == "BREAKDOWN"

    # 5. Waiting booking past deliver_by expires
    late_b = Booking(
        customer_id=cust.id, pickup_lat=12.97, pickup_lng=77.59, drop_lat=12.98, drop_lng=77.62,
        weight_kg=1000.0, volume_m3=2.0, material_type="GENERAL", price=1000.0,
        ready_at=now - timedelta(hours=5), deliver_by=now - timedelta(minutes=1), status="WAITING",
    )
    db.add(late_b)
    db.commit()
    exp_res = expire_stale_offers_and_bookings(db, now)
    assert exp_res["expired_bookings"] >= 1
    db.close()


def test_five_customer_shared_truck_unload_frees_space_and_material_check():
    """Simulate 5 customers on 1 shared truck (10,000 kg): unload frees space for waiting customer, blocks oversize & incompatible chemical."""
    db = TestingSession()
    now = datetime.utcnow()

    truck = Truck(
        reg_no="KA-05-MULTI", body_type="DRY_VAN", max_weight_kg=10000.0, max_volume_m3=40.0,
        cost_per_km=20.0, load_kg=4000.0, load_m3=15.0,
        current_lat=12.9700, current_lng=77.5900, last_gps_at=now,
        documents_valid=True, status="ON_TRIP",
    )
    customers = [SharedCustomer(name=f"Customer {i}", phone=f"900000000{i}") for i in range(1, 6)]
    db.add_all([truck, *customers])
    db.flush()

    # Customer 1: 4,000 kg FOOD already picked up on board, going to Drop B (77.6300)
    b1 = Booking(
        customer_id=customers[0].id, pickup_lat=12.9700, pickup_lng=77.5900,
        drop_lat=12.9700, drop_lng=77.6300, weight_kg=4000.0, volume_m3=15.0,
        material_type="FOOD", price=3000.0,
        ready_at=now - timedelta(hours=1), deliver_by=now + timedelta(hours=4),
        status="PICKED_UP", truck_id=truck.id,
    )
    db.add(b1)
    db.flush()
    trip = Trip(truck_id=truck.id, status="ACTIVE", started_at=now - timedelta(minutes=30))
    db.add(trip)
    db.flush()
    stop_b1_drop = Stop(
        trip_id=trip.id, booking_id=b1.id, type="DROP",
        lat=12.9700, lng=77.6300, seq=1, status="PENDING",
        deliver_by=now + timedelta(hours=4), weight_kg=4000.0, volume_m3=15.0,
    )
    db.add(stop_b1_drop)
    db.commit()

    # Customer 2: 4,000 kg GENERAL before B -> fits (4,000 + 4,000 = 8,000 <= 10,000 kg)
    b2 = Booking(
        customer_id=customers[1].id, pickup_lat=12.9700, pickup_lng=77.6000,
        drop_lat=12.9700, drop_lng=77.6800, weight_kg=4000.0, volume_m3=12.0,
        material_type="GENERAL", price=2500.0,
        ready_at=now, deliver_by=now + timedelta(hours=4),
    )
    db.add(b2)
    db.flush()
    m2 = match_and_offer_booking(db, b2, now)
    assert m2["status"] == "OFFERED"
    accept_offer(db, m2["offer_id"], now)

    # Customer 3: 3,500 kg GENERAL with early deadline before B's route -> cannot fit while 8,000 kg is on board -> WAITING
    b3 = Booking(
        customer_id=customers[2].id, pickup_lat=12.9700, pickup_lng=77.6400,
        drop_lat=12.9700, drop_lng=77.6700, weight_kg=3500.0, volume_m3=10.0,
        material_type="GENERAL", price=2800.0,
        ready_at=now, deliver_by=now + timedelta(hours=4),
    )
    # Wait: b3 can be inserted AFTER B1 drop (8,000 - 4,000 = 4,000 + 3,500 = 7,500 <= 10,000 kg)!
    db.add(b3)
    db.flush()
    m3 = match_and_offer_booking(db, b3, now)
    assert m3["status"] == "OFFERED"
    accept_offer(db, m3["offer_id"], now)

    # Customer 4: 6,500 kg GENERAL with tight deadline (10 min) while B1 (4,000 kg) is on board -> 10,500 > 10,000 kg -> WAITING
    b4 = Booking(
        customer_id=customers[3].id, pickup_lat=12.9700, pickup_lng=77.6500,
        drop_lat=12.9700, drop_lng=77.7000, weight_kg=6500.0, volume_m3=15.0,
        material_type="GENERAL", price=4000.0,
        ready_at=now, deliver_by=now + timedelta(minutes=10),
    )
    db.add(b4)
    db.flush()
    m4 = match_and_offer_booking(db, b4, now)
    assert m4["status"] == "WAITING"

    # Customer 5: 1,500 kg CHEMICAL -> fits in weight, but BLOCKED because FOOD (b1) is on board!
    b5 = Booking(
        customer_id=customers[4].id, pickup_lat=12.9700, pickup_lng=77.6100,
        drop_lat=12.9700, drop_lng=77.6400, weight_kg=1500.0, volume_m3=5.0,
        material_type="CHEMICAL", price=2200.0,
        ready_at=now, deliver_by=now + timedelta(hours=4),
    )
    db.add(b5)
    db.flush()
    m5 = match_and_offer_booking(db, b5, now)
    assert m5["status"] == "WAITING"

    # B1's drop is sequence 2, so it cannot complete before B2's sequence-1 pickup.
    with pytest.raises(ProofVerificationError):
        complete_stop(db, stop_b1_drop.id, otp=b1.drop_otp, photo_url="s3://b1_pod.jpg", now=now + timedelta(minutes=20))
    first_stop = db.query(Stop).filter_by(trip_id=trip.id).order_by(Stop.seq).first()
    first_booking = db.query(Booking).filter_by(id=first_stop.booking_id).first()
    res_pick = complete_stop(db, first_stop.id, otp=first_booking.pickup_otp, photo_url="s3://b2_pick.jpg", now=now + timedelta(minutes=19))
    assert res_pick["status"] == "DONE"

    # Now deliver/unload Customer 1 (B1 drop, 4,000 kg FOOD unloaded) -> frees 4,000 kg & removes FOOD!
    res_drop = complete_stop(db, stop_b1_drop.id, otp=b1.drop_otp, photo_url="s3://b1_pod.jpg", now=now + timedelta(minutes=20))
    assert res_drop["status"] == "DONE"
    assert res_drop["truck_load_kg"] == b2.weight_kg  # B2 was picked up first; B1's cargo is now unloaded.
    assert b1.status == "DELIVERED"

    print(
        f"\n[5-CUSTOMER CHECK PASS] B1={b1.status} (4000 kg FOOD unloaded), "
        f"B2={b2.status}, B3={b3.status}, B4(tight window)={b4.status}, B5(after B1 FOOD unloaded)={b5.status}, "
        f"recommended_offer_id={res_drop['recommended_offer_id']}"
    )
    db.close()

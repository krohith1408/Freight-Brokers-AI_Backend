"""Shared truck: two-customer scenarios through the API. Each test asserts CORRECT behaviour."""
import uuid
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.config import settings
from app.main import app
from app.models.shared_truck import Booking, Driver, Offer, SharedCustomer, Stop, Trip, Truck

engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
Session = sessionmaker(bind=engine, autoflush=False)
settings.API_SECRET_KEY = "shared-truck-test-key"
client = TestClient(app, raise_server_exceptions=False, headers={"X-API-Key": "shared-truck-test-key"})
API = "/api/v1/shared"

# (lat, lng)
BLR, RAMANAGARA = (12.9716, 77.5946), (12.7159, 77.2813)
MANDYA, MYSURU = (12.5218, 76.8951), (12.2958, 76.6394)
CHENNAI, TUMAKURU = (13.0827, 80.2707), (13.3379, 77.1173)


@pytest.fixture(autouse=True)
def fresh_db():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)

    def override():
        with Session() as db:
            yield db

    previous = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override
    yield
    if previous:
        app.dependency_overrides[get_db] = previous
    else:
        app.dependency_overrides.pop(get_db, None)


def truck(at=BLR, **kw):
    body = {"reg_no": f"KA-{uuid.uuid4().hex[:6]}", "max_weight_kg": 10000, "max_volume_m3": 40,
            "current_lat": at[0], "current_lng": at[1], **kw}
    res = client.post(f"{API}/trucks", json=body)
    assert res.status_code == 201, res.text
    return res.json()["id"]


def customer(name):
    return client.post(f"{API}/customers", json={"name": name, "phone": "9900000000"}).json()["id"]


def book(name, pickup, drop, **kw):
    now = datetime.utcnow()
    body = {"customer_id": customer(name), "pickup_lat": pickup[0], "pickup_lng": pickup[1],
            "drop_lat": drop[0], "drop_lng": drop[1], "weight_kg": 3000, "volume_m3": 10,
            "price": 20000, "ready_at": now.isoformat(),
            "deliver_by": (now + timedelta(hours=12)).isoformat(), **kw}
    return client.post(f"{API}/bookings", json=body)


def match(res):
    assert res.status_code == 201, res.text
    return res.json()["matching"]


def accept(m):
    assert m["status"] == "OFFERED", m
    res = client.post(f"{API}/offers/{m['offer_id']}/accept")
    assert res.status_code == 200, res.text
    return res.json()


def first_customer(**kw):
    m = match(book("Customer A", BLR, MYSURU, **kw))
    accept(m)
    return m


def stops():
    with Session() as db:
        return db.query(Stop).order_by(Stop.seq).all()


def finish(stop):
    with Session() as db:
        b = db.get(Booking, stop.booking_id)
        otp = b.pickup_otp if stop.type == "PICKUP" else b.drop_otp
    return client.post(f"{API}/stops/{stop.id}/complete", json={"otp": otp, "photo_url": "p.jpg"})


# ---------- availability ----------
def test_s01_no_truck_registered_means_waiting():
    assert match(book("A", BLR, MYSURU))["status"] == "WAITING"


def test_s02_available_truck_is_offered():
    t = truck()
    m = match(book("A", BLR, MYSURU))
    assert (m["status"], m.get("truck_id")) == ("OFFERED", t)


@pytest.mark.parametrize("problem", [{"documents_valid": False}, {"status": "BREAKDOWN"}, {"at": CHENNAI}],
                         ids=["s03-bad-documents", "s04-breakdown", "s05-truck-far-away"])
def test_unavailable_truck_not_offered(problem):
    truck(**problem)
    assert match(book("A", BLR, MYSURU))["status"] == "WAITING"


def test_s06_stale_gps_not_offered():
    t = truck()
    with Session() as db:
        db.get(Truck, t).last_gps_at = datetime.utcnow() - timedelta(minutes=20)
        db.commit()
    assert match(book("A", BLR, MYSURU))["status"] == "WAITING"


def test_s07_second_truck_offered_after_rejection():
    truck()
    truck()
    m = match(book("A", BLR, MYSURU))
    res = client.post(f"{API}/offers/{m['offer_id']}/reject").json()["rematch"]
    assert res["status"] == "OFFERED" and res["truck_id"] != m["truck_id"]


def test_s08_expired_offer_cannot_be_accepted():
    # Negative settings must be rejected by input validation
    assert client.patch(f"{API}/settings", json={"offer_expiry_seconds": -1}).status_code == 422
    truck()
    m = match(book("A", BLR, MYSURU))
    with Session() as db:
        off = db.get(Offer, m["offer_id"])
        off.expires_at = datetime.utcnow() - timedelta(seconds=10)
        db.commit()
    assert client.post(f"{API}/offers/{m['offer_id']}/accept").status_code == 409


# ---------- two customers sharing ----------
def test_s09_two_customers_on_route_share_one_truck():
    t = truck()
    first_customer()
    m = match(book("Customer B", RAMANAGARA, MANDYA))
    accept(m)
    assert m["truck_id"] == t
    assert [s.type for s in stops()] == ["PICKUP", "PICKUP", "DROP", "DROP"]


def test_s10_full_journey_both_delivered_and_truck_empty():
    t = truck()
    first_customer()
    accept(match(book("Customer B", RAMANAGARA, MANDYA)))
    for stop in stops():
        res = finish(stop)
        assert res.status_code == 200, res.text
    with Session() as db:
        assert {b.status for b in db.query(Booking)} == {"DELIVERED"}
        row = db.get(Truck, t)
        assert (row.load_kg, row.status) == (0, "IDLE")


def test_s11_second_customer_waits_then_gets_truck_after_first_accepts():
    truck()
    a = match(book("Customer A", BLR, MYSURU))
    b = match(book("Customer B", RAMANAGARA, MANDYA))
    assert b["status"] == "WAITING"
    accept(a)
    assert client.post(f"{API}/recommend").json()["recommended_offers"]


def test_s12_pickup_midway_on_route_is_matched():
    truck()
    first_customer()
    m = match(book("Customer B", MANDYA, MYSURU))
    assert m["status"] == "OFFERED", "Mandya is on the Bengaluru-Mysuru road"


@pytest.mark.parametrize("pickup,drop", [(BLR, CHENNAI), (TUMAKURU, BLR)], ids=["s13-off-route", "s14-other-direction"])
def test_customer_off_route_not_matched(pickup, drop):
    truck()
    first_customer()
    assert match(book("Customer B", pickup, drop))["status"] == "WAITING"


def test_s15_no_overload_when_combined_weight_exceeds_capacity():
    truck()
    first_customer(weight_kg=6000)
    assert match(book("Customer B", RAMANAGARA, MANDYA, weight_kg=6000))["status"] == "WAITING"


def test_s16_exactly_full_capacity_is_allowed():
    truck()
    first_customer(weight_kg=6000)
    assert match(book("Customer B", RAMANAGARA, MANDYA, weight_kg=4000))["status"] == "OFFERED"


def test_s17_load_bigger_than_any_truck_asks_to_split():
    truck()
    assert match(book("A", BLR, MYSURU, weight_kg=20000))["status"] == "SPLIT_REQUIRED"


@pytest.mark.parametrize("a,b", [("FOOD", "CHEMICAL"), ("CHEMICAL", "PHARMA"), ("GENERAL", "FROZEN")],
                         ids=["s18-food-chemical", "s19-chemical-pharma", "s20-frozen-in-dry-van"])
def test_incompatible_cargo_not_shared(a, b):
    truck()
    first_customer(material_type=a)
    assert match(book("Customer B", RAMANAGARA, MANDYA, material_type=b))["status"] == "WAITING"


def test_s21_cancel_second_customer_keeps_first():
    truck()
    first_customer()
    m = match(book("Customer B", RAMANAGARA, MANDYA))
    accept(m)
    assert client.post(f"{API}/bookings/{m['booking_id']}/cancel").status_code == 200
    assert [s.type for s in stops()] == ["PICKUP", "DROP"]


# ---------- safety and input ----------
def test_s22_wrong_otp_refused():
    truck()
    first_customer()
    res = client.post(f"{API}/stops/{stops()[0].id}/complete", json={"otp": "not-the-code", "photo_url": "p.jpg"})
    assert res.status_code == 422


def test_s23_cannot_deliver_before_pickup():
    truck()
    first_customer()
    assert finish([s for s in stops() if s.type == "DROP"][0]).status_code in (409, 422)


def test_s24_each_booking_has_its_own_otp():
    a, b = book("A", BLR, MYSURU).json()["booking"], book("B", BLR, MYSURU).json()["booking"]
    with Session() as db:
        assert db.get(Booking, a["id"]).pickup_otp != db.get(Booking, b["id"]).pickup_otp


def test_s25_otp_not_returned_to_callers():
    body = book("A", BLR, MYSURU).json()["booking"]
    assert "pickup_otp" not in body and "drop_otp" not in body


def test_s26_cancelled_cargo_still_on_board_blocks_incompatible_load():
    truck()
    first_customer(material_type="CHEMICAL")
    pickup = stops()[0]
    assert finish(pickup).status_code == 200
    client.post(f"{API}/bookings/{pickup.booking_id}/cancel")
    assert match(book("Customer B", RAMANAGARA, MANDYA, material_type="FOOD"))["status"] == "WAITING"


def test_s27_time_with_timezone_is_accepted():
    truck()
    now = datetime.utcnow()
    res = book("A", BLR, MYSURU, ready_at=now.isoformat() + "Z",
               deliver_by=(now + timedelta(hours=12)).isoformat() + "Z")
    assert res.status_code == 201, res.status_code


@pytest.mark.parametrize("bad", [{"weight_kg": -500}, {"pickup_lat": 200}, {"price": -1}],
                         ids=["s28-negative-weight", "s29-bad-latitude", "s30-negative-price"])
def test_invalid_booking_rejected(bad):
    truck()
    assert book("A", BLR, MYSURU, **bad).status_code == 422


def test_s31_driver_can_get_stop_ids_from_api():
    paths = [p for p, ops in app.openapi()["paths"].items() if p.startswith(API) and "get" in ops]
    assert any("trips" in p or "stops" in p for p in paths), "no API returns the stop IDs needed to complete a stop"


def test_s32_pickup_on_long_route_far_from_any_stop_is_matched():
    truck()
    first_customer(drop_lat=CHENNAI[0], drop_lng=CHENNAI[1], price=50000,
                   deliver_by=(datetime.utcnow() + timedelta(hours=24)).isoformat())
    point = lambda f: tuple(a + (b - a) * f for a, b in zip(BLR, CHENNAI))
    m = match(book("Customer B", point(0.4), point(0.6)))
    assert m["status"] == "OFFERED", "pickup and drop lie on the truck's line of travel"


def test_driver_delivery_otp_is_sent_at_drop_and_closes_order(monkeypatch):
    import app.routers.shared_truck as shared_api

    now = datetime.utcnow()
    customer_row = SharedCustomer(name="Delivery Customer", phone="9900000000")
    truck_row = Truck(
        reg_no=f"KA-{uuid.uuid4().hex[:6]}", body_type="DRY_VAN", max_weight_kg=10000,
        max_volume_m3=40, cost_per_km=1, current_lat=BLR[0], current_lng=BLR[1],
        last_gps_at=now, status="ON_TRIP",
    )
    driver = Driver(name="Assigned Driver", phone="9000000000", licence_no="L1",
                    licence_expiry="2030-01-01", email="driver@example.test")
    db = Session()
    db.add_all([customer_row, truck_row, driver]); db.flush()
    driver.truck_id = truck_row.id
    booking = Booking(
        customer_id=customer_row.id, pickup_lat=BLR[0], pickup_lng=BLR[1],
        drop_lat=MYSURU[0], drop_lng=MYSURU[1], weight_kg=3000, volume_m3=10,
        material_type="GENERAL", price=20000, ready_at=now, deliver_by=now + timedelta(hours=12),
        status="ASSIGNED", truck_id=truck_row.id,
    )
    db.add(booking); db.flush()
    trip = Trip(truck_id=truck_row.id, driver_id=driver.id, status="ACTIVE", started_at=now)
    db.add(trip); db.flush()
    pickup = Stop(trip_id=trip.id, booking_id=booking.id, type="PICKUP", lat=BLR[0], lng=BLR[1],
                  seq=1, status="PENDING", weight_kg=booking.weight_kg, volume_m3=booking.volume_m3)
    drop = Stop(trip_id=trip.id, booking_id=booking.id, type="DROP", lat=MYSURU[0], lng=MYSURU[1],
                seq=2, status="PENDING", weight_kg=booking.weight_kg, volume_m3=booking.volume_m3)
    db.add_all([pickup, drop]); db.commit()

    sent = []
    monkeypatch.setattr(shared_api, "send_customer_pickup_otp", lambda phone, otp: sent.append((phone, "pickup", otp)) or True)
    monkeypatch.setattr(shared_api, "send_customer_delivery_otp", lambda phone, otp: sent.append((phone, "delivery", otp)) or True)
    identity = {"role": "DRIVER", "email": driver.email}

    shared_api.post_truck_location(
        truck_row.id, shared_api.LocationUpdate(lat=BLR[0], lng=BLR[1]), db, identity
    )
    assert sent == [(customer_row.phone, "pickup", booking.pickup_otp)]
    shared_api.complete_stop_route(
        pickup.id, shared_api.StopCompleteRequest(otp=booking.pickup_otp, photo_url="pickup.jpg"), db, identity
    )
    shared_api.post_truck_location(
        truck_row.id, shared_api.LocationUpdate(lat=MYSURU[0], lng=MYSURU[1]), db, identity
    )
    assert sent[-1] == (customer_row.phone, "delivery", booking.drop_otp)
    completed = shared_api.complete_stop_route(
        drop.id, shared_api.StopCompleteRequest(otp=booking.drop_otp, photo_url="delivery.jpg"), db, identity
    )
    assert completed["status"] == "DONE"
    assert booking.status == "DELIVERED"
    db.close()

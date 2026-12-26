"""Failing tests written first for docker workers, unified CSV chunk quoting, duplicates, row errors, Celery disabled, and transfer COLLECT safety."""
import io
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.models.batch import BulkBatch, EmailOutbox
from app.models.operations import LaneRateHistory
from app.models.rfq import RFQRecord
from app.models.shared_truck import Booking, Driver, SharedCustomer, Stop, Trip, Truck
from app.services.freight_engine.routing import DistanceRoutingService
from app.services.shared_truck.matching import get_truck_onboard_bookings, get_truck_onboard_materials
from app.services.shared_truck.operations import ProofVerificationError, report_breakdown, transfer_booking_load
from email_queue import tasks as qtasks

engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def _override_db():
    db = TestingSession()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    monkeypatch.setattr(settings, "API_SECRET_KEY", "worker-transfer-key")
    monkeypatch.setattr(settings, "EMAIL_CELERY_ENABLED", True)
    monkeypatch.setattr(settings, "AUTO_SEND_COMPLETE_RFQ_QUOTES", True)
    monkeypatch.setattr(settings, "AUTO_SEND_MAX_AMOUNT", 10000.0)
    monkeypatch.setattr(settings, "AUTO_SEND_ALLOWED_SENDERS", "")
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    prev = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = _override_db
    yield
    if prev is not None:
        app.dependency_overrides[get_db] = prev
    else:
        app.dependency_overrides.pop(get_db, None)


client = TestClient(app, headers={"X-API-Key": "worker-transfer-key"})


def _sample_csv(rows: str) -> bytes:
    header = "customer_name,customer_email,customer_phone,origin_city,origin_state,origin_zip,destination_city,destination_state,destination_zip,pickup_date,delivery_date,commodity,weight_lbs,equipment_type\n"
    return (header + rows).encode("utf-8")


def test_1_docker_compose_has_quote_calc_and_email_send_workers():
    compose = (Path(__file__).resolve().parents[1] / "docker-compose.yml").read_text(encoding="utf-8")
    assert "quote_calc" in compose
    assert "email_send" in compose


def test_2_and_4_and_5_process_csv_chunk_uses_inbox_gates_duplicates_and_row_errors(monkeypatch):
    monkeypatch.setattr(settings, "AUTO_SEND_ALLOWED_SENDERS", "allowed@example.com")
    monkeypatch.setattr(
        DistanceRoutingService,
        "calculate",
        staticmethod(lambda master_lane, origin_coords=None, destination_coords=None: {
            "road_distance_miles": 663.0, "estimated_driving_hours": 10.5,
            "route_status": "CALCULATED", "route_provider": "OSRM",
            "route_geometry": None, "route_segments": None,
            "truck_restrictions_checked": False, "source": "OSRM",
        }),
    )
    with TestingSession() as db:
        db.add(LaneRateHistory(
            origin_zip="30301", destination_zip="33101",
            origin_city="Atlanta", origin_state="GA",
            destination_city="Miami", destination_state="FL",
            equipment_type="Dry Van", carrier_cost=1800, customer_rate=2160,
            effective_date="2026-12-01",
        ))
        batch = BulkBatch(filename="mix.csv", stored_path="/tmp/mix.csv", auto_send=True, status="QUEUED", total_rows=4)
        db.add(batch)
        db.commit()
        bid = batch.id

    rows = [
        # Row 1: valid & allowed -> auto-approved + outbox created
        {"customer_name": "A", "customer_email": "allowed@example.com", "customer_phone": "305-555-0100",
         "origin_city": "Atlanta", "origin_state": "GA", "origin_zip": "30301",
         "destination_city": "Miami", "destination_state": "FL", "destination_zip": "33101",
         "pickup_date": "2027-01-15", "delivery_date": "2027-01-17", "commodity": "Beverages",
         "weight_lbs": "34000", "equipment_type": "Dry Van"},
        # Row 2: duplicate of Row 1 in same chunk -> MUST NOT create second outbox row
        {"customer_name": "A", "customer_email": "allowed@example.com", "customer_phone": "305-555-0100",
         "origin_city": "Atlanta", "origin_state": "GA", "origin_zip": "30301",
         "destination_city": "Miami", "destination_state": "FL", "destination_zip": "33101",
         "pickup_date": "2027-01-15", "delivery_date": "2027-01-17", "commodity": "Beverages",
         "weight_lbs": "34000", "equipment_type": "Dry Van"},
        # Row 3: NOT in allowlist -> MUST stay PENDING_REVIEW (no outbox row)
        {"customer_name": "B", "customer_email": "blocked@example.com", "customer_phone": "305-555-0101",
         "origin_city": "Atlanta", "origin_state": "GA", "origin_zip": "30301",
         "destination_city": "Miami", "destination_state": "FL", "destination_zip": "33101",
         "pickup_date": "2027-01-15", "delivery_date": "2027-01-17", "commodity": "Beverages",
         "weight_lbs": "34000", "equipment_type": "Dry Van"},
        # Row 4: invalid weight -> counted as FAILED with row number & reason
        {"customer_name": "C", "customer_email": "allowed@example.com", "customer_phone": "305-555-0102",
         "origin_city": "Atlanta", "origin_state": "GA", "origin_zip": "30301",
         "destination_city": "Miami", "destination_state": "FL", "destination_zip": "33101",
         "pickup_date": "2027-01-15", "delivery_date": "2027-01-17", "commodity": "Beverages",
         "weight_lbs": "-100", "equipment_type": "Dry Van"},
    ]
    with patch.object(qtasks, "SessionLocal", TestingSession):
        res = qtasks.process_csv_chunk.run(bid, rows, True, None)

    assert res["outbox_created"] == 1
    assert res["failed"] == 1
    assert any(e["row"] == 4 for e in res.get("row_errors", []))


def test_6_upload_csv_returns_503_when_celery_disabled(monkeypatch):
    monkeypatch.setattr(settings, "EMAIL_CELERY_ENABLED", False)
    csv_bytes = _sample_csv("A,a@ex.com,305-555-0100,Atlanta,GA,30301,Miami,FL,33101,2027-01-15,2027-01-17,Food,30000,Dry Van\n")
    res = client.post(
        "/api/v1/rfq/upload-csv-and-send",
        files={"file": ("rfqs.csv", io.BytesIO(csv_bytes), "text/csv")},
    )
    assert res.status_code == 503


def test_7_transfer_collect_onboard_material_and_single_pending_transfer():
    db = TestingSession()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    cust = SharedCustomer(name="Cust", phone="9900112233")
    t1 = Truck(
        reg_no="TR-T7-BRK", body_type="DRY_VAN", max_weight_kg=10000, max_volume_m3=40,
        cost_per_km=20, load_kg=2000, load_m3=5, current_lat=12.97, current_lng=77.59,
        last_gps_at=now, documents_valid=True, status="ON_TRIP", lifecycle_status="READY_TO_LOAD",
    )
    t2 = Truck(
        reg_no="TR-T7-RES", body_type="DRY_VAN", max_weight_kg=10000, max_volume_m3=40,
        cost_per_km=20, load_kg=0, load_m3=0, current_lat=12.97, current_lng=77.59,
        last_gps_at=now, documents_valid=True, status="IDLE", lifecycle_status="READY_TO_LOAD",
    )
    t3 = Truck(
        reg_no="TR-T7-RES2", body_type="DRY_VAN", max_weight_kg=10000, max_volume_m3=40,
        cost_per_km=20, load_kg=0, load_m3=0, current_lat=12.97, current_lng=77.59,
        last_gps_at=now, documents_valid=True, status="IDLE", lifecycle_status="READY_TO_LOAD",
    )
    db.add_all([cust, t1, t2, t3])
    db.flush()
    b = Booking(
        customer_id=cust.id, pickup_lat=12.97, pickup_lng=77.59, drop_lat=12.98, drop_lng=77.62,
        weight_kg=2000, volume_m3=5, material_type="FOOD", allow_sharing=False, price=3000,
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
    report_breakdown(db, t1.id, now)

    res = transfer_booking_load(db, t1.id, b.id, t2.id, now=now)
    assert res["status"] == "COLLECT_SCHEDULED"

    # Rescue truck t2 MUST see FOOD awaiting collection in material & onboard/sharing checks!
    assert "FOOD" in get_truck_onboard_materials(db, t2.id)
    assert any(x.id == b.id for x in get_truck_onboard_bookings(db, t2.id))

    # Second pending transfer for the same booking MUST be rejected!
    with pytest.raises(ProofVerificationError):
        transfer_booking_load(db, t1.id, b.id, t3.id, now=now)
    db.close()

"""
Test verification of master data CSV generation and dataset formats.
"""

import os
import csv
from pathlib import Path
import pytest

from download_and_build_master_data import (
    MASTER_DATA_DIR,
    CSV_CENSUS_ZIP,
    CSV_EIA_DIESEL,
    CSV_MASTER_ALL
)

def _read_csv(filepath):
    with open(filepath, mode="r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        return list(reader)

def test_master_data_directory_and_csv_files_exist():
    """Verify that master_data directory and active CSVs exist and are non-empty."""
    assert MASTER_DATA_DIR.exists()
    assert MASTER_DATA_DIR.is_dir()

    for csv_file in [CSV_CENSUS_ZIP, CSV_EIA_DIESEL, CSV_MASTER_ALL]:
        assert csv_file.exists(), f"Missing CSV: {csv_file}"
        assert csv_file.stat().st_size > 0, f"Empty CSV: {csv_file}"

def test_census_zip_coordinates_format():
    rows = _read_csv(CSV_CENSUS_ZIP)
    assert len(rows) >= 10
    fieldnames = list(rows[0].keys())
    assert "zip" in fieldnames
    assert "lat" in fieldnames
    assert "lon" in fieldnames
    zips = [r["zip"] for r in rows]
    assert "90001" in zips
    assert "75201" in zips

def test_eia_diesel_prices_format():
    rows = _read_csv(CSV_EIA_DIESEL)
    assert len(rows) >= 5
    fieldnames = list(rows[0].keys())
    assert "price_per_gallon" in fieldnames
    assert "region_code" in fieldnames
    for r in rows:
        assert float(r["price_per_gallon"]) > 2.0

def test_master_freight_costs_format():
    rows = _read_csv(CSV_MASTER_ALL)
    assert len(rows) >= 10
    fieldnames = list(rows[0].keys())
    assert "customer_price_est" in fieldnames
    assert "carrier_cost_est" in fieldnames
    assert "fuel_cost" in fieldnames
    assert "effective_mpg" in fieldnames
    assert "rate_per_mile" in fieldnames
    for r in rows:
        assert float(r["customer_price_est"]) > float(r["carrier_cost_est"])


def test_transport_vehicles_master_data_format_and_lookup():
    from decimal import Decimal
    from app.services.freight_engine.vehicle import VehicleCostService

    vehicles_csv = MASTER_DATA_DIR / "transport_vehicles.csv"
    assert vehicles_csv.exists()
    rows = _read_csv(vehicles_csv)
    assert len(rows) >= 15

    codes = {r["vehicle_code"] for r in rows}
    for expected in ("DRY_VAN", "REEFER", "FLATBED", "STEP_DECK", "BOX_TRUCK", "SPRINTER_VAN", "HOTSHOT", "TANKER", "HEAVY_HAUL"):
        assert expected in codes

    VehicleCostService.load_vehicles(force_reload=True)
    dry_van = VehicleCostService.calculate("53 ft Dry Van", Decimal("1000"), weight_lbs=38000)
    assert dry_van["normalized_equipment"] == "DRY_VAN"
    assert dry_van["capacity_verified"] is True
    assert dry_van["maximum_payload_lbs"] == 45000
    assert dry_van["capacity_status"] == "WITHIN_CAPACITY"

    over_weight = VehicleCostService.calculate("Box Truck", Decimal("200"), weight_lbs=15000)
    assert over_weight["normalized_equipment"] == "BOX_TRUCK"
    assert over_weight["capacity_status"] == "OVER_CAPACITY"

    reefer = VehicleCostService.calculate("53R", Decimal("100"), weight_lbs=40000)
    assert reefer["normalized_equipment"] == "REEFER"
    assert reefer["equipment_surcharge"] == Decimal("50.00")


def test_gmail_material_to_vehicle_quote_and_confirmation_flow(monkeypatch):
    """End-to-end test: Gmail RFQ without equipment -> material check -> vehicle selection -> cost -> send -> customer confirm."""
    from decimal import Decimal
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.database import Base
    from app.models.rfq import RFQRecord
    from app.services.freight_engine.routing import DistanceRoutingService
    from app.services.freight_engine.vehicle import VehicleCostService
    from app.services.quotation_automation import (
        create_inbox_quotation,
        deliver_approved_quotation,
        record_quote_thread_reply,
    )
    from email_extractor.models import EmailRecord

    # 1. Verify material-based vehicle recommendations
    assert VehicleCostService.recommend_vehicle_for_material(commodity="Frozen Seafood")["vehicle_code"] == "REEFER"
    assert VehicleCostService.recommend_vehicle_for_material(commodity="Steel Coils", weight_lbs=42000)["vehicle_code"] == "FLATBED"
    assert VehicleCostService.recommend_vehicle_for_material(commodity="Excavator", weight_lbs=65000)["vehicle_code"] == "HEAVY_HAUL"
    assert VehicleCostService.recommend_vehicle_for_material(commodity="Liquid Chemicals", weight_lbs=40000)["vehicle_code"] == "TANKER"

    # 2. Mock OSRM routing for offline test
    monkeypatch.setattr(
        DistanceRoutingService,
        "calculate",
        staticmethod(lambda master_lane, origin_coords=None, destination_coords=None: {
            "road_distance_miles": 1443.12,
            "estimated_driving_hours": 24.91,
            "route_status": "CALCULATED",
            "route_provider": "OSRM_ROUTED",
            "route_geometry": None,
            "route_segments": None,
            "truck_restrictions_checked": False,
            "source": "OSRM / OpenStreetMap / DOT Highway Circuity",
        }),
    )

    sent_messages = []
    def _fake_sender(to, subject, text, **kwargs):
        sent_messages.append({"to": to, "subject": subject, "text": text, **kwargs})
        return {"message_id": "<quote-confirm-1@freightiq.local>"}

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()

    source_email = EmailRecord(
        account_email="broker@example.com",
        uid="gmail-101",
        folder="INBOX",
        message_id="<gmail-rfq-101@customer.com>",
        sender_email="buyer@freshfoods.com",
        subject="Quote request for Frozen Produce LA to Dallas",
        recipient_email=["broker@example.com"],
        cc=[],
        bcc=[],
        raw_headers={},
    )
    session.add(source_email)
    session.flush()

    # RFQ arrived from Gmail with material ("Frozen Produce") but NO equipment_type specified
    rfq = RFQRecord(
        source_email_id=source_email.id,
        source_type="SHARED_INBOX",
        is_rfq=True,
        customer_name="Alex Morgan",
        customer_email="buyer@freshfoods.com",
        customer_phone="312-555-0199",
        origin_city="Los Angeles",
        origin_state="CA",
        origin_zip="90001",
        destination_city="Dallas",
        destination_state="TX",
        destination_zip="75201",
        pickup_date="2026-12-15",
        commodity="Frozen Produce",
        equipment_type=None,
        weight_lbs=38000,
        special_requirements=[],
        missing_fields=[],
    )
    session.add(rfq)
    session.commit()

    # 3. Auto-select vehicle from material, calculate cost, and auto-approve
    quote, auto_send = create_inbox_quotation(session, rfq, allow_auto_send=True)
    assert auto_send is True
    assert quote.status == "APPROVED"
    assert rfq.equipment_type == "53' Refrigerated (Reefer)"
    assert quote.result["shipment"]["normalized_equipment"] == "REEFER"
    assert quote.result["shipment"]["vehicle_selection_source"] == "MATERIAL_MATCH"
    assert quote.approved_amount > Decimal("0")

    # 4. Send quote email + PDF to customer for confirmation
    delivery = deliver_approved_quotation(session, quote, rfq, sender=_fake_sender)
    assert delivery["sent"] is True
    assert quote.status == "SENT"
    assert rfq.customer_response_status == "AWAITING_REPLY"
    assert len(sent_messages) == 1
    assert "53' Refrigerated (Reefer)" in sent_messages[0]["text"]
    assert "CONFIRM" in sent_messages[0]["text"]

    # 5. Customer replies to confirm
    reply = record_quote_thread_reply(
        session,
        "broker@example.com",
        "INBOX",
        "gmail-102",
        {
            "raw_headers": {"In-Reply-To": "<quote-confirm-1@freightiq.local>"},
            "sender_email": "buyer@freshfoods.com",
            "subject": "Re: Quote request for Frozen Produce LA to Dallas",
            "body_text": "Confirmed, please proceed and book this load.",
            "recipient_email": ["broker@example.com"],
            "cc": [],
            "bcc": [],
        },
        is_read=False,
    )
    session.commit()
    session.refresh(rfq)
    assert reply["customer_response_status"] == "ACCEPTED"
    assert rfq.customer_response_status == "ACCEPTED"

    session.close()
    engine.dispose()


def test_ollama_llm_rfq_extractor(monkeypatch):
    """Verify Ollama /api/chat structured JSON extraction and evidence grounding."""
    import json
    from app.config import settings
    from app.services import llm_rfq_extractor

    monkeypatch.setattr(settings, "LLM_PROVIDER", "ollama")
    monkeypatch.setattr(settings, "OLLAMA_BASE_URL", "http://localhost:11434")
    monkeypatch.setattr(settings, "OLLAMA_MODEL", "qwen2.5:7b-instruct")
    assert llm_rfq_extractor.active_provider() == "ollama"
    assert llm_rfq_extractor.configured() is True

    email_text = (
        "Please quote Frozen Seafood from Los Angeles, CA 90001 to Dallas, TX 75201. "
        "Pickup 2026-12-20, delivery 2026-12-22, weight 38000 lbs."
    )

    class _FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "message": {
                    "content": json.dumps({
                        "is_rfq": True,
                        "rfq_classification": "SPOT_QUOTE",
                        "confidence_score": 0.95,
                        "customer_name": None,
                        "customer_email": None,
                        "customer_phone": None,
                        "customer_company": None,
                        "origin_raw": "Los Angeles, CA 90001",
                        "origin_city": "Los Angeles",
                        "origin_state": "CA",
                        "origin_zip": "90001",
                        "destination_raw": "Dallas, TX 75201",
                        "destination_city": "Dallas",
                        "destination_state": "TX",
                        "destination_zip": "75201",
                        "pickup_date": "2026-12-20",
                        "pickup_time_window": None,
                        "delivery_date": "2026-12-22",
                        "delivery_time_window": None,
                        "equipment_type": None,
                        "commodity": "Frozen Seafood",
                        "weight_lbs": 38000,
                        "pallet_count": None,
                        "dimensions": None,
                        "special_requirements": [],
                        "evidence": {
                            "customer_name": None,
                            "customer_email": None,
                            "customer_phone": None,
                            "customer_company": None,
                            "origin_raw": "Los Angeles, CA 90001",
                            "origin_city": "Los Angeles",
                            "origin_state": "CA",
                            "origin_zip": "90001",
                            "destination_raw": "Dallas, TX 75201",
                            "destination_city": "Dallas",
                            "destination_state": "TX",
                            "destination_zip": "75201",
                            "pickup_date": "2026-12-20",
                            "pickup_time_window": None,
                            "delivery_date": "2026-12-22",
                            "delivery_time_window": None,
                            "equipment_type": None,
                            "commodity": "Frozen Seafood",
                            "weight_lbs": "38000 lbs",
                            "pallet_count": None,
                            "dimensions": None,
                        },
                    })
                }
            }

    called = {}
    def _fake_post(url, headers=None, json=None, timeout=None):
        called["url"] = url
        called["model"] = json["model"]
        called["format"] = json["format"]
        return _FakeResponse()

    monkeypatch.setattr(llm_rfq_extractor.httpx, "post", _fake_post)

    result = llm_rfq_extractor.extract({
        "full_text": email_text,
        "subject": "Quote request",
        "sender_email": "buyer@example.com",
        "sender_name": "Alex",
    })
    assert called["url"] == "http://localhost:11434/api/chat"
    assert called["model"] == "qwen2.5:7b-instruct"
    assert result["is_rfq"] is True
    assert result["commodity"] == "Frozen Seafood"
    assert result["weight_lbs"] == 38000
    assert result["customer_email"] == "buyer@example.com"
    assert result["equipment_type"] == "53' Refrigerated (Reefer)"
    assert result["evidence_map"]["equipment_type"]["source_location"] == "material_vehicle_prediction"
    assert "equipment_type" not in result["missing_fields"]

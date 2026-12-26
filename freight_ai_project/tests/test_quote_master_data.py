from types import SimpleNamespace
import os
import pytest

from app.services.quote_service import QuoteService
from app.routers.rfq import _customer_quote_email


def test_master_lane_cache_reloads_when_csv_changes(tmp_path, monkeypatch):
    from app.services import quote_service

    data_dir = tmp_path / "master_data"
    data_dir.mkdir()
    csv_path = data_dir / "master_freight_costs.csv"
    header = "origin_zip,destination_zip,origin_city,origin_state,destination_city,destination_state\n"
    csv_path.write_text(header + "60609,75201,Chicago,IL,Dallas,TX\n", encoding="utf-8")
    monkeypatch.setattr(quote_service, "ROOT_DIR", tmp_path)
    monkeypatch.setattr(QuoteService, "_master_cost_rows", None)
    monkeypatch.setattr(QuoteService, "_master_cost_rows_mtime_ns", None)

    first = QuoteService._load_master_rows("master_freight_costs.csv", "_master_cost_rows")
    assert ("60609", "75201") in first

    csv_path.write_text(header + "75201,60609,Dallas,TX,Chicago,IL\n", encoding="utf-8")
    stat = csv_path.stat()
    os.utime(csv_path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    refreshed = QuoteService._load_master_rows("master_freight_costs.csv", "_master_cost_rows")

    assert ("60609", "75201") not in refreshed
    assert ("75201", "60609") in refreshed


def _known_lane(equipment="Dry Van"):
    return {
        "origin_city": "Los Angeles", "origin_state": "CA", "origin_zip": "90001",
        "destination_city": "Dallas", "destination_state": "TX", "destination_zip": "75201",
        "equipment_type": equipment, "weight_lbs": 35000, "special_requirements": [],
        "missing_fields": [],
    }


def test_known_lane_uses_master_data_cost_and_osrm_distance():
    QuoteService._master_cost_rows = None
    QuoteService._master_route_rows = None
    breakdown = QuoteService.calculate_detailed_quote(_known_lane())
    assert breakdown["road_miles"] == 1443.12
    assert breakdown["distance_source"] == "OSRM / OpenStreetMap live road route"
    assert breakdown["pricing_source"] == "master_data/master_freight_costs.csv"
    assert breakdown["pricing_recommendations"]["recommended_quote"] == 3384.26


def test_equipment_adjustments_are_added_to_master_lane_price():
    base = QuoteService.calculate_detailed_quote(_known_lane("Dry Van"))
    reefer = QuoteService.calculate_detailed_quote(_known_lane("Reefer"))
    assert reefer["pricing_recommendations"]["recommended_quote"] > base["pricing_recommendations"]["recommended_quote"]
    assert reefer["equipment_and_accessorials"]["equipment_surcharge"] > 0


def test_customer_quote_replies_to_source_without_exposing_internal_costs():
    rfq = SimpleNamespace(
        customer_email="buyer@example.com", customer_name="Avery Buyer", status="APPROVED",
        draft_quote_amount=3500.0, quote_currency="USD", pickup_date="2026-12-01",
        delivery_date="2026-12-03", equipment_type="Dry Van",
        source_email=SimpleNamespace(subject="RFQ request", message_id="<source@example.com>"),
    )
    breakdown = QuoteService.calculate_detailed_quote(_known_lane())
    email = _customer_quote_email(rfq, breakdown)
    assert email["to"] == "buyer@example.com"
    assert email["subject"] == "Re: RFQ request"
    assert email["in_reply_to"] == "<source@example.com>"
    assert "Total quote: $3,500.00 USD" in email["text"]
    assert "Broker Margin" not in email["text"]


def test_approved_quote_sends_once_and_saves_quoted_status(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from fastapi import HTTPException
    from app.database import Base
    from app.models.rfq import RFQRecord
    from email_extractor.models import EmailRecord
    from app.routers import rfq as rfq_routes

    sent = []
    monkeypatch.setattr(rfq_routes, "send_email", lambda to, subject, text, **kwargs: sent.append((to, subject, kwargs)))
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    source = EmailRecord(account_email="inbox@example.com", uid="1", folder="INBOX",
                         message_id="<request@example.com>", subject="Need a freight quote",
                         recipient_email=["inbox@example.com"], cc=[], bcc=[], raw_headers={})
    session.add(source); session.flush()
    rfq = RFQRecord(source_email_id=source.id, source_type="SHARED_INBOX", is_rfq=True,
        customer_email="customer@example.com", customer_name="Avery", origin_city="Los Angeles",
        origin_state="CA", origin_zip="90001", destination_city="Dallas", destination_state="TX",
        destination_zip="75201", equipment_type="Dry Van", missing_fields=[], special_requirements=[],
        status="APPROVED", draft_quote_amount=3500.0, quote_currency="USD")
    from app.services.quotation_automation import quote_approval_hash
    from app.services.quote_service import QuoteService
    breakdown = QuoteService.calculate_detailed_quote({
        "origin_city": rfq.origin_city, "origin_state": rfq.origin_state, "origin_zip": rfq.origin_zip,
        "destination_city": rfq.destination_city, "destination_state": rfq.destination_state,
        "destination_zip": rfq.destination_zip, "equipment_type": rfq.equipment_type,
        "missing_fields": [], "special_requirements": [],
    })
    rfq.carrier_cost_amount = breakdown["carrier_cost_total"]
    rfq.quote_breakdown = {
        "approval_hash": quote_approval_hash(rfq, rfq.draft_quote_amount, rfq.carrier_cost_amount),
    }
    session.add(rfq); session.commit(); session.refresh(rfq)

    result = rfq_routes.send_customer_quote(rfq.id, session)
    assert result["sent"] is True
    assert result["quote_amount"] == 3500.0
    assert rfq.status == "QUOTED"
    assert rfq.quote_sent_at is not None
    assert rfq.customer_price_amount == 3500.0
    assert rfq.carrier_cost_amount is not None
    assert sent[0][0] == ["customer@example.com"]
    assert sent[0][1] == "Re: Need a freight quote"
    assert sent[0][2]["in_reply_to"] == "<request@example.com>"

    with pytest.raises(HTTPException) as exc:
        rfq_routes.send_customer_quote(rfq.id, session)
    assert exc.value.status_code == 409
    assert len(sent) == 1
    session.close(); engine.dispose()
